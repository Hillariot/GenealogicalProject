# Итоговый отчёт интеграции Backend и NLP — этап 3

Дата: 12 декабря 2026 года. Ветка: integration/backend-nlp.

## 1. Итог и оценка готовности

Доступные локальные проверки завершены. Рабочий Backend/NLP-код этапа 2 сохранён: дополнительный review и выполненные тесты не потребовали изменения production-пайплайна. Добавлены регрессии приватности и миграции, PostgreSQL-варианты cache race тестов, opt-in сценарий сравнения существующей модели и инструкции стенда/выпуска.

Кеш Hybrid и документная память остаются выключенными по умолчанию. Реальная модель не вызывалась. Слияние с main, push, PR и развёртывание не выполнялись.

| Состояние | Оценка | Обоснование |
|---|---|---|
| К рассмотрению Pull Request | **READY WITH LIMITATIONS** | Diff, происхождение, локальные тесты и инструкции доступны для review. Это оценка готовности материала к рассмотрению, не создание PR и не формальное принятие |
| К слиянию с main | **NOT READY** | Не закрыты DevBridge acceptance, чистая deployment-lock сборка, HTTP Frontend/полный legacy-набор и обязательные инфраструктурные проверки |
| К развёртыванию | **NOT READY** | Не выполнены реальные PostgreSQL/Redis/RQ/Compose/build/readiness/persistence/restore drills |
| К включению новых NLP-механизмов | **NOT READY** | Нет real-model quality/resource A/B и инфраструктурных гонок; default остаётся opt-in=false |

Подготовка этапа 3 выполнена в пределах доступной среды. **Релиз не объявляется готовым.**

## 2. SHA, состояние Git и полнота интеграции

- Исходный main: **49679da244a72d0d717c3562c97a303ac5cacdb9**.
- Исходный SHA программного кода этапа 2: **ba3a33493d3c0f783a4c8579e41aca63043ffc8f**.
- HEAD при начале этапа 3: **68be9020babc3fdd79cdeeee78154e4dc3f7395e** — только отчёт поверх ba3a3349.
- Итоговый SHA кода/тестов/сценария этапа 3: **3965c58a78e241ab2670bfc1dc68af6beacbc177**.
- Последующий коммит сохраняет этот отчёт и уточнение документации; исполняемый код после 3965c58 не меняется.

Коммит 3965c58: Add final integration regressions and release verification scenarios. Изменены девять файлов: три API test-файла, сценарий модели с пятью тестами и четыре документа/ссылки. Позднее в инструкции исправлен переписанный tag Redis на существующий в Compose 7.4.5-bookworm; конфигурация сервисов не менялась.

| Включённый источник | SHA | Merge-коммит |
|---|---|---|
| origin/devbridge/A/HYBRID-INTEGRATION | 6f2b526bff694ca0ed6201a107851176baec4051 | c6830115ba6ba1370f25157ef9de9598edd07df9 |
| origin/devbridge/nlp/reviewer-resolver-optimization | 598277d85d9ad8157d503be8bb6ec6bfb19b160d | 0ed1dcd5b10a4e1af24d2b71fad16e6553cc0635 |
| A-05, уже в базе | 32673342534999786e7f9c5f926c353a2e36eb85 | Повторного слияния нет |

Коммиты реализации этапов 2.2/2.3: 8a4e7fb2f092de9c429fc01c0abf4060a3e6e336 и 38c23bbe4546afc87a2186f9e667c308465a83c2; общее ограничение Reviewer исправлено в ba3a3349.

Повторно проверены ancestry обоих источников и A-05, diff относительно базы, отсутствие конфликтных маркеров и unmerged entries, неизменность защищённых ресурсов. На 3965c58 diff содержит 85 файлов, включая исходные developer reports/profiles из согласованных веток; случайных новых исполняемых компонентов не выявлено. apps/api/src и extraction/src **побайтно не изменены относительно ba3a3349**.

15 исходных SHA-256 в hybrid-provenance.json снова сверены с Git blobs HYBRID-STRUCTURE 03dbd27e4b7bcf7f885374d7a63f2377b2478e28. Пакет/тесты и интеграционные адаптации описаны в [отчёте этапа 2](integration-stage-2-report.md). HYBRID-STRUCTURE и experimental/qwen38-agent 38133629ed2db04c2d4e302a9f0cc4ba6d85b83b целиком не объединялись.

main/origin/main остались на 49679da…, локальная и origin NLP-ветки — на 598277d8…, origin A/B/experimental — на приведённых SHA. Нового Fetch в этапе 3 не выполнялось; актуальность удалённого сервера после Fetch этапа 2 не заявляется. Перед будущим merge человеку нужно снова сверить refs.

AGENTS.md внешнего и вложенного проектов прочитаны, context MAIN-INTEGRATION сгенерирован. Доверенный devbridge.yaml, contracts/contract lock, packages/models и ядро DevBridge не менялись. Перезаписи истории и создания вложенного Git нет.

## 3. Соответствие исходной задаче и review

| Область | Проверенный результат | Оставшееся ограничение |
|---|---|---|
| Backend/API и очередь | Доверенный reuse_user_id берётся из authenticated scope/internal author; наследуется retry/followup; mixed/unknown scope становится NULL | Реальные multi-process PostgreSQL/RQ гонки не выполнены |
| Общие/приватные документы | Доступ/роль/активность повторно проверяются при snapshot/commit; cache ORM ограничен user+document | Отзыв доступа под реальной PG-конкуренцией требует стенда |
| Управляемый кеш | Поток пишет только CacheBuffer; транзакция держит document lock, проверяет lease/token до/после; TTL/квоты/dispatcher; удаление всех кешей документа транзакционно | Нагрузка PG, темп TTL и глобальный объём не измерены |
| Reviewer-кеш | Backend per-provider ReviewCache(0), общий кеш клиента очищается; приватных межзаданийных ответов в Worker-кеше не остаётся | Остановить уже исполняющийся HTTP запрос мгновенно нельзя |
| Контекст документа | Frozen manifest; изолированные копии памяти страницы; bounded items/chars; retry восстанавливается из валидных успешных страниц | Большие реальные документы и ресурсы не измерены |
| OCR/Hybrid | Сохранены структурные units, геометрические границы, batching и одиночный fallback; старую геометрию после коррекции не подставляют | Реального OCR/GPU-прогона нет |
| Reviewer/Resolver | Общая политика standard/hybrid; бюджет дополнительных физических completion включает retry и родительский лимит; circuit stop распространяется между страницами | MockTransport не доказывает совместимость конкретного llama.cpp |
| Доказательства/решения | Resolver повторяет RecordProof, сохраняет primary/альтернативы/proposed; память не является доказательством; ручные решения находятся вне его записей | Качество на реальной модели требует ручной приёмки корпуса |
| Форматы/идемпотентность | Reader 1.0/1.1; явная 1.1 для reviews/diagnostics; семантическое сравнение исключает телеметрию; fingerprint сохраняет значимые настройки | Старый reader/readiness до интеграции не гарантированно совместим |
| Модель/конфигурация | Opt-in defaults сохранены; revision обязателен для reuse; нет замены модели/весов/runtime | Фактические alias/GGUF/checksum/hardware 27B в этой среде неизвестны |

Review включал lock ordering document→job→user, fenced запись/удаление, наследование actor scope, memory lifecycle, повторную DTO/RecordProof проверку, дополнительные запросы и миграционный путь. Нового подтверждённого дефекта рабочего пайплайна не обнаружено. Это вывод по просмотренному коду и выполненным проверкам, не доказательство отсутствия всех инфраструктурных гонок.

Добавлены следующие проверки:

- После переноса shared→private другого владельца и отзыва Alice snapshot/commit больше не разрешают reuse; Bob не видит Alice-кеш даже пока документ shared.
- Явный upgrade 0014→0015 сохраняет legacy job/страницу/kind и NULL scope, создаёт пустой кеш; повторный upgrade безопасен.
- Четыре существующие cache/memory/timeout/delete регрессии теперь параметризованы SQLite и PostgreSQL. PG-варианты здесь skipped, а не passed.
- Пять тестов будущего model matrix: dry-run не создаёт модельный клиент/файлы, план содержит десять сочетаний, non-loopback endpoint и выход за output root отклоняются.

Новая архитектура не вводилась; производственные очередь/хранилище/Worker не переписывались.

## 4. Окружение и воспроизводимость

Использована .verification/stage2/runtime: Python 3.12.16, существующие curated .pth и локальные каталоги пакетов. Старые .venv и nlp01-env не удалялись. Полная инвентаризация: .verification/stage3/environment.json.

Из 65 сравнённых закреплённых требований **23 расходятся либо отсутствуют**. Примеры:

| Пакет | Deployment lock | Доступное окружение |
|---|---|---|
| FastAPI | 0.162.0 | 0.165.0 |
| Pydantic / core | 2.14.3 / 2.50.4 | 2.14.4 / 2.50.5 |
| SQLAlchemy | 2.0.57 | 2.0.58 |
| psycopg | 3.3.8 | 3.3.9 |
| Redis | 8.1.0 | 8.2.0 |
| Uvicorn | 0.54.0 | отсутствует |
| six | 1.17.0 | отсутствует |
| setuptools | 80.9.0 | 84.2.1 |

Dockerfile использует Linux Python 3.12.12; Windows Python 3.12.16 не подтверждает Linux lock parity.

Попытки pip download --no-index и обычного download requirements.lock/requirements-test.lock завершились exit=1: настроенный источник не предоставил alembic==1.20.1. Отдельная попытка uvicorn==0.54.0 также exit=1. Это наблюдение о текущем источнике/окружении, не утверждение о существовании версий во всех публичных индексах. Lock не менялся, чистая установка и pip check deployment-окружения не подтверждены.

Для проверки Search packaging создана отдельная .verification/stage3/package-env с теми же локальными зависимостями, но с **настоящим wheel Search**, установленным через pip --no-index --no-deps --target. Wheel собран из Git archive без build isolation/сети; subprocess -I действительно импортирует site-packages, без ослабления assertion. Это проверка конкретного wheel, не чистая установка всех зависимостей.

Node найден, npm отсутствует. Имеющиеся node_modules позволили запустить tsc/Vite/Vitest напрямую через Node CLI. Метаданные 193 установленных JS-пакетов совпали по версиям с package-lock.json; это не clean npm ci и не доказательство целостности всех файлов.

Docker/Podman, PostgreSQL CLI/server, Redis CLI/server и llama-server не найдены; тестовые PostgreSQL/Redis URL не заданы. Системное ПО не устанавливалось, production не использовался.

## 5. Выполненные автоматические проверки

### Полные доступные наборы

Числа P/F/E/S означают passed/failed/errors/skipped. Наборы пересекаются; их нельзя суммировать.

| Набор | P / F / E / S | SHA прогона | Свидетельство в .verification/stage3 |
|---|---|---|---|
| DevBridge, полный tests | **407 / 0 / 0 / 4** | 68be902 | core.json/log/xml |
| Backend/API, первоначальный полный | **438 / 0 / 0 / 371** | 68be902 | api-initial.json |
| Backend/API, окончательный полный | **440 / 0 / 0 / 377** | **3965c58** | api.json/log/xml |
| Extraction/NLP, полный | **309 / 0 / 0 / 94** | **3965c58**, повтор | extraction.json/log/xml |
| Recognition, полный сервисный | **11 / 0 / 0 / 0** | 68be902 | recognition.json/log/xml |
| Genealogy, доступная часть + integration | **523 / 0 / 0 / 4** | 68be902 | genealogy-available.json/log/xml |
| Search, полный tests+integration с установленным wheel | **232 / 0 / 0 / 32** | 68be902 | search-complete.json/log/xml |
| OpenList, полный | **235 / 0 / 0 / 0** | 68be902 | openlist.json/log/xml |
| Infra profiles + model plan | **25 / 0 / 0 / 0** | **3965c58** | infra.json/log/xml |
| Расширенная регрессия | **116 / 0 / 0 / 81** | **3965c58** | regression-final.json/log/xml |

Окончательная расширенная регрессия включает test_queue, test_document_deletion, test_database, весь test_hybrid_backend, test_nlp_reuse_scope, test_privacy_migrations и infra/tests. Она шире прежнего набора этапа 2 и повторена на окончательном SHA кода.

На 68be902 также выполнены initial extraction 309/94 и infra 20/0; после добавления пяти новых infra-тестов повторено 25/0. Локальные smoke-прогоны новых проверок: scope 3 passed/3 skipped; privacy migration 7/7; model plan tests 5 passed; затем они повторно вошли в финальные полные/регрессионные прогоны.

Производственный Python-код и Frontend не изменились после начальных полных прогонов. После добавления test/scenario-кода повторены затронутые Backend, extraction, infra, Ruff и OpenAPI; неизменённые наборы повторно ради одного документа не запускались.

### Frontend, OpenAPI и статические проверки

| Проверка | Результат |
|---|---|
| TypeScript tsc -b --pretty false | exit=0 |
| Vite production build в изолированный .verification/stage3/web-dist | exit=0 |
| Vitest unit/UI | **188 passed**, 0 failed/pending; 26 suites |
| Vitest backend HTTP | exit=1: **1 setup error**, 4 tests pending/не выполнены |
| Vitest workflow HTTP | exit=1: **1 setup error**, 3 tests pending/не выполнены |
| scripts/export_openapi.py --check | exit=0, повтор на 3965c58 |
| openapi-typescript 7.13.0 во временный файл | exit=0, файл побайтно совпал с src/api/schema.d.ts |
| Ruff check . | exit=0 на 3965c58 |
| Ruff format --check . | exit=0, **582 файла** на 3965c58 |
| Принятые общие контракты | 9, issues=[]; checksum/resources неизменны |
| Доверенный stub-demo | passed на 3965c58 |

HTTP Frontend-наборы не стартовали из-за ModuleNotFoundError: uvicorn в fixture.py. Семь pending tests не считаются успешными пропусками инфраструктуры. ASGI API-тесты и UI MockTransport не заменяют эти реальные loopback HTTP-сценарии.

В Backend-прогоне 26 warnings: в том числе Starlette/httpx deprecation и pytest record_property/xunit2. Они не скрыты и не трактуются как инфраструктурные доказательства.

### Команды фактических прогонов

Основной интерпретатор P = .verification/stage2/runtime/Scripts/python.exe. Search использует .verification/stage3/package-env/Scripts/python.exe.

Python-наборы запускались отдельно:

~~~text
P -B -m pytest tests
P -B -m pytest examples/genealogy-service/apps/api/tests
P -B -m pytest examples/genealogy-service/services/extraction/tests
P -B -m pytest examples/genealogy-service/services/recognition/tests
P -B -m pytest examples/genealogy-service/services/genealogy/tests examples/genealogy-service/services/genealogy/integration
P -B -m pytest examples/genealogy-service/services/search/tests examples/genealogy-service/services/search/integration
P -B -m pytest examples/genealogy-service/integrations/openlist/tests
P -B -m pytest examples/genealogy-service/infra/tests
~~~

Общие фактические флаги: -p no:cacheprovider --basetemp <repo>/.verification/s3-<name> --junitxml <repo>/.verification/stage3/<name>.xml. Для integration выставлен PYTHONPATH на apps/api/tests. Полные argv/cwd/Python/SHA/exit/duration записаны в одноимённых JSON; локальные файлы не являются формальными DevBridge receipts.

Доступный Genealogy-прогон использует явные:
--ignore=examples/genealogy-service/services/genealogy/tests/test_direct_kinship_ext05.py и
--ignore=examples/genealogy-service/services/genealogy/tests/test_historical_names.py.
Это только команда выборочного доступного прогона; исходные тесты/конфигурация не отключались. Полный Genealogy-набор не объявлен пройденным.

Расширенная регрессия:

~~~text
P -B -m pytest examples/genealogy-service/apps/api/tests/test_queue.py examples/genealogy-service/apps/api/tests/test_document_deletion.py examples/genealogy-service/apps/api/tests/test_database.py examples/genealogy-service/apps/api/tests/test_hybrid_backend.py examples/genealogy-service/apps/api/tests/test_nlp_reuse_scope.py examples/genealogy-service/apps/api/tests/test_privacy_migrations.py examples/genealogy-service/infra/tests
~~~

Остальные команды:

~~~text
P -B -m ruff check .
P -B -m ruff format --check .
P -B examples/genealogy-service/apps/web/scripts/export_openapi.py --check
node node_modules/typescript/bin/tsc -b --pretty false
node node_modules/vite/bin/vite.js build --outDir <repo>/.verification/stage3/web-dist --emptyOutDir
node node_modules/vitest/vitest.mjs run --maxWorkers=2 --reporter=json --outputFile <evidence>/vitest-results.json
node node_modules/vitest/vitest.mjs run --config vitest.backend.config.ts --maxWorkers=1 --reporter=json --outputFile <evidence>/web-backend-results.json
node node_modules/vitest/vitest.mjs run --config vitest.workflow.config.ts --maxWorkers=1 --reporter=json --outputFile <evidence>/web-workflow-results.json
node node_modules/openapi-typescript/bin/cli.js src/api/openapi.json -o <evidence>/schema.d.ts
~~~

Node-команды выполнялись из apps/web, с WEB_TEST_PYTHON=P; <evidence> — абсолютный .verification/stage3. npm script build соответствует двум последовательным tsc/Vite-командам. Системная установка Node/npm не выполнялась.

## 6. Обнаруженные проблемы и исправления

| Проблема | Фактический результат | Действие |
|---|---|---|
| Первоначальный Genealogy collection | 4 errors: Natasha и общий test_database | Добавлен документированный API test path в окружение; доступные модули пройдены, два legacy-модуля остаются недоступны |
| Первоначальный Search collection | 6 errors: test_database не найден | PYTHONPATH исправлен, исходники тестов не менялись |
| Search после исправления пути | 1 failed, 231 passed, 32 skipped: -I импортировал checkout вместо installed wheel | Собран/установлен настоящий wheel в отдельную среду; повтор 232 passed/32 skipped без изменения assertion |
| Frontend backend/workflow fixture | 2 setup failures, 7 tests не выполнены | Установлена причина Uvicorn; попытка получить закреплённый wheel неуспешна, tests не ослаблялись |
| Deployment lock | Download exit=1, Alembic/Uvicorn не предоставлены источником | Расхождения зафиксированы, lock не изменён |
| Недостаточное покрытие новых cache тестов PostgreSQL | Четыре теста имели только SQLite parameter | Добавлены PG-варианты для следующего стенда, честно skipped здесь |
| Нет отдельной проверки private transfer/revoked actor и точного 0014→0015 | Пробелы регрессий | Добавлены тесты, SQLite пройден, PG skipped |
| Существующая общая инструкция отката не выделяла 0015/1.1 | Возможность неверного прочтения оператором | Добавлена специальная инструкция и явные ссылки/ограничение старого образа |

Ранние collection/setup ошибки не выдаются за ошибки NLP-алгоритма или за пройденные тесты. Подтверждённой runtime-регрессии, требующей нового изменения производственного кода, не найдено.

## 7. Что подтверждено локально, а что нет

Реально выполнялись SQLite/Alembic-транзакции, файловые hardlink/atomic storage операции, потоки и Event-синхронизация, ASGI API, Node сборка/UI tests и isolated Python import установленного Search wheel.

Qwen/OCR в автоматических API/extraction тестах — MockTransport/фикстуры; брокер — FakeRedis в доступных ветках. Root OCR skips требуют Tesseract/Iskra/RapidOCR assets. 94 extraction skips относятся к необязательному legacy extra. Backend/Search/Genealogy integration skips включают PostgreSQL, настоящие блокировки и RQ/TCP/multi-process сценарии.

**Не выполнены:**

- Настоящее применение миграции к PostgreSQL, fresh/upgrade/locks/fencing под несколькими процессами.
- Redis/RQ multi-worker recovery/kill/redelivery и настоящая readiness.
- docker compose config/build/start, locked Linux images, volumes persistence.
- Backup/restore drill и проверка rollback-образа.
- Полный Genealogy/legacy Extraction без недостающих extras.
- HTTP Frontend/backend/workflow из-за Uvicorn.
- Чистые Python lock install/npm ci.
- Реальные Qwen3.8-27B/OCR/GPU quality/latency/VRAM измерения.

SQLite, FakeRedis, MockTransport, YAML parser и offline SQL **не названы инфраструктурными проверками**. Production и серверы вычислительных узлов не опрашивались.

## 8. Миграции и совместимость данных

Head остаётся 0015_nlp_reuse_scope с родителем 0014_a052_job_page_integrity. Новых миграций этапа 3 нет. Nullable scope сохраняет старые задания без reuse; cache таблица — производные ограниченные JSON с FK и TTL.

Проверены SQLite fresh/repeat/metadata parity, сохранность данных и новый явный 0014→0015. Реальный PostgreSQL вариант подготовлен, но не выполнен. Offline SQL из этапа 2 не заменяет его.

ExtractionResult читает 1.0/1.1. Старые immutable артефакты и решения не переписывались. Миграция аддитивна, однако readiness старого образа и старый reader 1.1 могут быть несовместимы; простой возврат старого Docker digest **не является подтверждённым откатом**.

Безопасный функциональный откат использует совместимый reader 1.0/1.1 и схему 0015 с выключенными новыми флагами. Для точного возврата старого образа нужен согласованный проверенный backup БД + files_data + results_data до обновления, новые тома/отдельный Redis, сохранение/перенос последующих пользовательских решений и отзыв восстановленных сессий. Автоматический downgrade запрещён.

## 9. Формальная приёмка DevBridge

Свежие результаты на 3965c58:

| Команда после P -m devbridge --project examples/genealogy-service | Результат |
|---|---|
| contracts | 9, issues=[] |
| test --check stub-demo | passed |
| workspace check EXT-06 | failed, **34 conflicts** |
| workspace check EXT-10-2 | failed, **44 conflicts** |
| git record-task EXT-06 3965c58… --base 49679da… | exit=2, No Git repository at project root |
| git record-task EXT-10-2 3965c58… --base 49679da… | exit=2, та же причина |

Workspace-конфликты вызваны узкими областями исторических задач, не охватывающими общий apps/api + extraction + infra diff. Принятие по этим задачам не закрыто.

Код GitAdapter.discover/is_repository намеренно требует .git непосредственно в project root и совпадение show-toplevel. Вложенный управляемый пример не удовлетворяет условию. Вложенный репозиторий, ссылка на .git, изменение ядра и обход проверок не создавались.

Минимальное предложение для отдельного согласования: координационный интеграционный проект на **существующем внешнем Git root** с отдельной задачей, prefixed paths, согласованным интегратором/участниками и trusted checks. Это потребует отдельного согласования root-level devbridge.yaml; он здесь не создавался. Дальше — свежая .devbridge история, checkpoint/cycle, реальные A/B/C reviews для exact head/checksums и новые workspace/record-task/readiness.

Подробная процедура в [инструкции стенда](examples/genealogy-service/infra/integration-verification.md#формальная-приёмка-devbridge). Локальные IDs/receipts не доказывают личность и не заменяют review. Формальная приёмка не объявлена успешной.

## 10. Реальная модель: подготовленный сценарий

[backend_nlp_matrix.py](examples/genealogy-service/services/extraction/experiment/backend_nlp_matrix.py) использует прежние QwenClient/Hybrid, load_cases/evaluate и telemetry_summary. Default — plan-only; --execute обязателен, endpoint ограничен loopback/tunnel к отдельному непродуктивному экземпляру. Модель/weights/runtime скрипт не загружает и не заменяет.

Dry-run выполнен: **executed=false, measurements=null**, десять допустимых сочетаний standard/hybrid, Reviewer on/off, cache/memory on/off. Найдено девять размеченных excerpts Kozlovka, 61 reference value; source_docx_verified=false, поскольку оригинал DOCX не предоставлялся. Существующий source issue сохранён. Это анализ эталона/плана, не результат модели.

Реальное выполнение записывает cold/warm/control проходы в новые каталоги, фактические HTTP/completion/retry, время, качество/coverage и RSS. GPU sampling/серверная память измеряются отдельно; null не заменяется оценкой.

Standalone library cache матрицы **не равен управляемому DB-кешу Backend**. Поэтому инструкция содержит отдельный настоящий Backend job-сценарий, warm new-job, пользовательскую изоляцию, изменение версии/manifest, retry/cancel/delete и ручную проверку доказательств. Для полноразмерных OCR документов указаны существующие newspaper transcripts/outcomes; несуществующая разметка фактов не выдумана.

Все реальные измерения остаются будущими; фактические alias/checksum/ресурсы существующей 27B подтверждает оператор на стенде.

## 11. Подготовленные инструкции

- [Выпуск, Central/вычислительные узлы, env, миграция, backup, запуск, мониторинг и откат](examples/genealogy-service/infra/integration-release.md).
- [Локальные/PG/Redis/Docker/restore команды, multi-worker drill, model matrix и DevBridge](examples/genealogy-service/infra/integration-verification.md).
- [Обновлённая техническая документация Hybrid](examples/genealogy-service/apps/api/docs/hybrid-nlp.md).
- [Общая deployment-инструкция с явной ссылкой на ограничение 0015/1.1](examples/genealogy-service/infra/deployment.md).
- [Исполняемый opt-in сценарий модели](examples/genealogy-service/services/extraction/experiment/backend_nlp_matrix.py), пять автоматических проверок его plan/endpoint/output guards.

Журналы, JUnit, Node JSON, wheels, environment/lock comparison и dry-run план сохранены только в игнорируемой .verification/stage3. .devbridge не коммитится. Код/документация сохранены локально в интеграционной ветке.

## 12. Действия человека перед слиянием и развёртыванием

1. Рассмотреть diff и ограничения; подтвердить реальное review владельцами областей. Сверить свежие main/source refs без автоматического изменения веток.
2. Согласовать способ формальной DevBridge приёмки, область/конфигурацию/checks и выполнить fresh acceptance на точном финальном SHA.
3. Подготовить разрешённые locked wheels/npm/base images; выполнить чистый Linux build/install/pip check/npm ci, полный legacy и HTTP Frontend наборы.
4. На одноразовых PostgreSQL/Redis выполнить fresh/0014→0015, multi-worker/fencing/cancel/delete, recovery/readiness и persistence; проверить отсутствие необъяснённых skips.
5. Провести согласованный backup/restore/rollback drill с сохранением решений после backup.
6. Подтвердить прежние model/runtime/weights checksum; провести воспроизводимое real-model A/B, evidence/quality/resource review на непродуктивном экземпляре.
7. Только после закрытия gates отдельно разрешить слияние/публикацию и тестовое развёртывание. Новые NLP-механизмы включать постепенно по инструкции, после drain/restart и наблюдения.

На этом этапе работа остановлена. Main/ветки разработчиков и защищённые ресурсы сохранены; push, PR, production-доступа и развёртывания нет.
