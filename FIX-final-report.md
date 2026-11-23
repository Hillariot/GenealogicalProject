# FIX-01 + FIX-02 — Итог пакета исправлений «Истоки»

Дата: 23 ноября 2026 года. Исходная локальная ветка main использовалась только как база первого этапа. Дальнейшая работа выполнена в существующей `fix/ui-functional-improvements` и прежнем worktree, с сохранением всех правок FIX-01. Отчёт FIX-01 сохранён без изменений; текущие итоги — здесь и в FIX-02-report.md.

## Перечень исправлений

1. Загрузка: frontend проверяет расширение, пустоту и лимит; backend проверяет расширение и фактическое декодированное содержимое PNG/JPG/JPEG/TIF/TIFF/WebP/BMP, отклоняет повреждения и подмену. Некорректный файл не создаёт документ/OCR-задачу. Многостраничность из отдельных страниц сохранена. WebP/BMP допущены к прежнему OCR input conversion без изменения алгоритмов/моделей; оригиналы сохраняются без перекодирования.
2. Авторизация: прежняя stateful AuthSession адаптирована к HttpOnly/Secure/SameSite cookie, ограниченному сроку и same-origin CSRF. Действующая сессия восстанавливается при открытии/обновлении, синхронизируется между сменами cookie во вкладках; logout отзывает её в БД. Чувствительных токенов в localStorage нет. Bearer API сохранён.
3. Поддержка: кликабельный `support@barbarisnetwork.com` с правильным mailto в прежнем дизайне.
4. Развёртывание: Compose передаёт AUTH_COOKIE_SECURE с default true; локальный HTTP override документирован. Production-конфигурация не применялась.
5. Удаление: researcher-only DELETE с CSRF, подтверждением/отменой, точечным транзакционным purge, fencing queued/running work, idempotent repeat и durable file cleanup. Другие документы/упоминания/факты/общие файлы сохраняются. Для неоднозначных общих relationship-свидетельств — 409, без необоснованного cascade.
6. Навигация: диагональная стрелка открывает прежнюю карточку нужного документа у `#ocr` с понятным tooltip; готовы/не готовы/не найдены обрабатываются прежними компонентами.

Техническое задание и алгоритмы OCR не изменены; модели генеалогических сущностей не перепроектировались. Добавлены необходимые platform bookkeeping tables и контролируемая миграция, без новых тяжёлых зависимостей. package.json/package-lock.json не менялись; SHA-256 lockfile: `77e536722ddb0a22a97de041b1d62b723493010877e95e05d79f250a17401a0b`.

## Изменённые файлы всего пакета

- `FIX-01-report.md`
- `FIX-02-report.md`
- `FIX-final-report.md`
- `examples/genealogy-service/apps/api/docs/auth-operations.md`
- `examples/genealogy-service/apps/api/docs/document-deletion.md`
- `examples/genealogy-service/apps/api/docs/uploads.md`
- `examples/genealogy-service/apps/api/migrations/versions/0009_fix02_deletion.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/auth.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/config.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/deletion_models.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/dispatcher.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/document_cleanup.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/file_storage.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/json_storage.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/main.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/models.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/repositories/documents.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/repositories/queue.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/routes/auth.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/routes/documents.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/schemas/auth.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/services/auth.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/services/document_deletion.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/services/documents.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/services/results.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/session_cookies.py`
- `examples/genealogy-service/apps/api/tests/test_auth.py`
- `examples/genealogy-service/apps/api/tests/test_database.py`
- `examples/genealogy-service/apps/api/tests/test_document_deletion.py`
- `examples/genealogy-service/apps/api/tests/test_extraction_pipeline.py`
- `examples/genealogy-service/apps/api/tests/test_fix01.py`
- `examples/genealogy-service/apps/api/tests/test_results.py`
- `examples/genealogy-service/apps/api/tests/test_search_index.py`
- `examples/genealogy-service/apps/api/tests/test_uploads.py`
- `examples/genealogy-service/apps/web/README.md`
- `examples/genealogy-service/apps/web/src/App.tsx`
- `examples/genealogy-service/apps/web/src/api/client.ts`
- `examples/genealogy-service/apps/web/src/api/openapi.json`
- `examples/genealogy-service/apps/web/src/api/schema.d.ts`
- `examples/genealogy-service/apps/web/src/api/types.ts`
- `examples/genealogy-service/apps/web/src/auth/AuthProvider.tsx`
- `examples/genealogy-service/apps/web/src/components/DeleteDocumentDialog.tsx`
- `examples/genealogy-service/apps/web/src/components/OcrWorkspace.tsx`
- `examples/genealogy-service/apps/web/src/components/UploadForm.tsx`
- `examples/genealogy-service/apps/web/src/pages/Catalog.tsx`
- `examples/genealogy-service/apps/web/src/pages/Document.tsx`
- `examples/genealogy-service/apps/web/src/pages/Login.tsx`
- `examples/genealogy-service/apps/web/tests/archive-client.test.ts`
- `examples/genealogy-service/apps/web/tests/auth.test.tsx`
- `examples/genealogy-service/apps/web/tests/backend/client.test.ts`
- `examples/genealogy-service/apps/web/tests/backend/fixture.py`
- `examples/genealogy-service/apps/web/tests/backend/workflow.test.tsx`
- `examples/genealogy-service/apps/web/tests/catalog.test.tsx`
- `examples/genealogy-service/apps/web/tests/client.test.ts`
- `examples/genealogy-service/apps/web/tests/document-navigation.test.tsx`
- `examples/genealogy-service/apps/web/tests/match-client.test.ts`
- `examples/genealogy-service/apps/web/tests/persons-client.test.ts`
- `examples/genealogy-service/apps/web/tests/relationship-client.test.ts`
- `examples/genealogy-service/apps/web/tests/upload.test.tsx`
- `examples/genealogy-service/infra/.env.example`
- `examples/genealogy-service/infra/README.md`
- `examples/genealogy-service/infra/compose.yaml`
- `examples/genealogy-service/services/recognition/src/genealogy_ocr/adapters.py`
- `examples/genealogy-service/tasks/FIX-01-INPUT.json`
- `examples/genealogy-service/tasks/FIX-01.json`
- `examples/genealogy-service/tasks/FIX-02.json`

Список включает оба незакоммиченных этапа относительно текущего HEAD. node_modules/dist/.verification/.devbridge — игнорируемые локальные артефакты, в доставку исходников не входят. Локальные task/receipt IDs не доказывают внешнее согласование и не заменяют code review.

## Автоматическое тестирование и регрессии

| Проверка | Фактический результат |
|---|---|
| Полный backend `python -m pytest examples/genealogy-service/apps/api/tests -q` | **275 passed, 316 skipped**, 22 предупреждения |
| Целевые deletion + database/migration tests | **41 passed, 42 skipped**; пересекаются с полным backend-прогоном |
| Полный frontend `vitest run`, без исключений | **162 passed**, 21 файл, включая дерево |
| Реальный web API client (`vitest.backend.config.ts`) | **3 passed, 1 skipped** (PostgreSQL) |
| Реальный UI workflow (`vitest.workflow.config.ts`) | **3 passed**, включая оба этапа |
| `npm run build`: TypeScript + Vite | **passed** |
| Общий root `python -m pytest -q` | **344 passed, 4 skipped** (опциональные реальные OCR-профили) |
| `python -m ruff check .` | **passed** |
| `python -m ruff format --check .` | **passed** |
| Prettier изменённых frontend-файлов | **passed** |
| Полный `npm run format:check` | **failed**: только исходное форматирование неизменённого `src/styles.css` |
| PostgreSQL migration SQL generation и сравнение SQLite metadata | **passed** внутри database tests; не равно исполнению на PostgreSQL |
| Доверенный DevBridge `stub-demo` и workspace check FIX-02 | **passed**, task передан в review |
| `git diff --check` | **passed** |

В фактически выполненных сценариях регрессий не обнаружено: верифицированы разрешённые/некорректные изображения, cookie reload/reopen/expiry/logout/replay/CSRF, ссылка поддержки, удаление/отмена/роль/повтор/ошибки/поздняя задача/сохранность чужих данных, OCR navigation и существующее дерево. Это заключение ограничено тестами, а не предположением об успешной работе всех окружений. Пропущенные сценарии не зачтены как passed.

Первые воспроизводящие проверки FIX-01 выявляли старый CSRF/допуск WebP/BMP; они исправлены и прошли повтор. В FIX-02 проверены rollback перед unlink, повтор FS cleanup, безопасный отказ общей ревизии и сериализация общих файлов. Существующие тесты миграций дополнены ожиданием новой head.

## Ограничения

- Выделенные PostgreSQL/Redis endpoints не настроены. Повторные короткие подключения к 127.0.0.1:5432 и :6379 вне песочницы не установились; Docker/psql/redis-cli не найдены в PATH. Новая инфраструктура не поднималась. PostgreSQL-specific миграция/конкурентность и настоящий Redis/RQ остаются непроверенными; fakeredis/SQLite не заменяют эти проверки.
- Общая междокументная relationship-ревизия или зависимость от неё приводит к **409 и полному rollback**, сохраняя все данные. Автоматическое расцепление таких общих свидетельств, их переписывание и принудительное удаление не реализованы. Без отдельного согласованного механизма такой документ удалить нельзя; простое «отклонить связь» не обещает снятия этого ограничения.
- При недоступном хранилище, повреждении байтов/ключей, отказе прав или занятом Windows-файле физическая очистка может остаться pending. БД уже удалена, API/UI явно показывают это состояние. Повтор выполняют существующий dispatcher, повторный DELETE либо операторский bounded CLI; при постоянной ошибке требуется разбор оператором. Полное физическое стирание при cleanup_pending=true не утверждается.
- Production, настоящий HTTPS/Nginx, Docker runtime, реальные OCR-модели и поведение файловых volume на сервере не проверялись. В репозитории нет Nginx-конфигурации. Фоновая работа теряет право публикации сразу после commit, но уже начатые вычисления/скачивания могут завершить отмену или закрыть поток в пределах прежних heartbeat/timeout механизмов.
- Адрес поддержки и протокол mailto проверены автоматическими UI-тестами; запуск конкретного системного почтового приложения не выполнялся. Он зависит от настроенного обработчика на устройстве пользователя.
- Общий Prettier остаётся незелёным из-за исходного styles.css; этот файл не менялся в пакете.


## Действия перед интеграцией и развёртыванием

1. Получить code review удаления и миграции. На выделенных loopback PostgreSQL *_test и Redis DB 15 выполнить пропущенные интеграционные/конкурентные сценарии: claim/delete/publish, повторный DELETE, общие файлы, rollback и восстановление cleanup journal. Новую разрушительную ветку PostgreSQL нельзя считать проверенной только по SQLite и генерации SQL.
2. До применения схемы создать согласованный проверенный backup БД и обоих файловых хранилищ, остановить API/worker/dispatcher writers. В целевом backend-окружении явно выполнить `alembic upgrade head`; новая обязательная head — **0009_fix02_deletion**. Миграция не запускается приложением автоматически, downgrade отключён. Проверить права DB application role на новые таблицы и trigger function при отдельной роли мигратора.
3. Совместно обновить frontend/API/worker/dispatcher и проверить readiness по новой head. Обеспечить работу существующего dispatcher для cleanup intent; при необходимости оператор может выполнить `python -m genealogy_api.document_cleanup` (одна ограниченная партия). Не запускать эти команды против production в рамках этой задачи.
4. Проверить фактический ingress: frontend и /api на одном HTTPS origin, сохранение /api prefix, Cookie/Set-Cookie/X-Session-Mode/X-CSRF-Token, no-store, отсутствие cookie Domain rewriting и утечки секретов в логи. Если Nginx ограничивает методы, разрешить DELETE в существующем API location. AUTH_COOKIE_SECURE оставить true при HTTPS, включая HTTP upstream.
5. Выполнить браузерный HTTPS smoke: upload всех разрешённых форматов/отказ неверных, reload/reopen/смена сессии, CSRF-отказ, logout/replay/expiry, OCR-переход для готовой/неготовой страницы и 404, отмена/подтверждение удаления, активная задача и восстановление после рестарта. Отдельно проверить реальные OCR-профили и системный mailto handler.
6. Принять явное решение по ограничению общих междокументных свидетельств и по исходному style-check долгу styles.css. Без этого не выдавать пакет за безусловно принятый для всех классов документов.

Обязательная новая операция на целевой БД — migration 0009_fix02_deletion. Она пока применялась только в тестовых локальных БД. Фактическую необходимость правки Nginx нельзя установить без его конфигурации; возможное ограничение DELETE следует проверить. Новых серверов/репозиториев, автомерджа, production-изменений или удалений реальных пользовательских данных не выполнялось.

## Git и готовность

- Текущая ветка: `fix/ui-functional-improvements`.
- Git HEAD SHA: `7e3f0e201199d6a37acc5e2edd040524cfa07fd2`.
- Все правки остаются незакоммиченными. Commit, push, merge, PR и deployment в рабочем репозитории не выполнялись. Временные тестовые Git-репозитории изолированы.
- FIX-01-report.md и прежние изменения сохранены; FIX-02 не изменял существующий OCR-адаптер, проверен его исходный хеш на начало этапа.

**Готово к техническому ревью и подготовке интеграции, но не к безусловному объявлению пакета полностью готовым.** До интеграции в main нужно подтвердить новую разрушительную PostgreSQL-миграцию/конкурентность на выделенной БД и принять описанный безопасный отказ для общих междокументных свидетельств. До production дополнительно нужны реальный Redis, HTTPS/Nginx/volume smoke и процедуры cleanup/backup. Слияние в main здесь не выполнялось.
