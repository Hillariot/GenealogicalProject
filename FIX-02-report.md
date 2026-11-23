# FIX-02 — Управление документами и итоговая проверка

Дата: 23 ноября 2026 года. Работа продолжена в прежней ветке `fix/ui-functional-improvements` и прежнем worktree. FIX-01 и его отчёт сохранены. Production и реальные пользовательские данные не затрагивались.

## 1. Внесённые изменения

В каталоге документов у исследователя добавлена кнопка «Удалить» в существующем стиле. Нативный modal dialog показывает название выбранного документа и предупреждение «Вы действительно хотите удалить этот документ? Это действие нельзя отменить». Отмена/закрытие до подтверждения не отправляют DELETE. Повторное нажатие во время запроса блокируется. Ошибка оставляет диалог и понятное сообщение; после успеха список перечитывается с сохранением фильтра и корректировкой страницы. Отдельно отображается отложенная физическая очистка.

Добавлен совместимый с прежними маршрутами `DELETE /api/v1/documents/{document_id}`. Ответ 200: `{document_id, deleted: true, cleanup_pending}`. Неизвестный ID — 404; повтор уже подтверждённого удаления — 200 с актуальным состоянием очистки. Новая схема не меняет прежние DTO чтения/загрузки, расширены OpenAPI и frontend types. CORS учитывает DELETE; same-origin cookie/CSRF модель FIX-01 сохранена.

## 2. Изменённые компоненты

Относительно начала FIX-02 изменены/добавлены:

- `FIX-02-report.md`
- `FIX-final-report.md`
- `examples/genealogy-service/apps/api/docs/auth-operations.md`
- `examples/genealogy-service/apps/api/docs/document-deletion.md`
- `examples/genealogy-service/apps/api/docs/uploads.md`
- `examples/genealogy-service/apps/api/migrations/versions/0009_fix02_deletion.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/deletion_models.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/dispatcher.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/document_cleanup.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/file_storage.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/json_storage.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/main.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/models.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/repositories/documents.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/repositories/queue.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/routes/documents.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/services/document_deletion.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/services/results.py`
- `examples/genealogy-service/apps/api/tests/test_auth.py`
- `examples/genealogy-service/apps/api/tests/test_database.py`
- `examples/genealogy-service/apps/api/tests/test_document_deletion.py`
- `examples/genealogy-service/apps/api/tests/test_results.py`
- `examples/genealogy-service/apps/api/tests/test_search_index.py`
- `examples/genealogy-service/apps/web/README.md`
- `examples/genealogy-service/apps/web/src/api/client.ts`
- `examples/genealogy-service/apps/web/src/api/openapi.json`
- `examples/genealogy-service/apps/web/src/api/schema.d.ts`
- `examples/genealogy-service/apps/web/src/api/types.ts`
- `examples/genealogy-service/apps/web/src/components/DeleteDocumentDialog.tsx`
- `examples/genealogy-service/apps/web/src/components/OcrWorkspace.tsx`
- `examples/genealogy-service/apps/web/src/pages/Catalog.tsx`
- `examples/genealogy-service/apps/web/src/pages/Document.tsx`
- `examples/genealogy-service/apps/web/tests/backend/client.test.ts`
- `examples/genealogy-service/apps/web/tests/backend/workflow.test.tsx`
- `examples/genealogy-service/apps/web/tests/catalog.test.tsx`
- `examples/genealogy-service/apps/web/tests/client.test.ts`
- `examples/genealogy-service/apps/web/tests/document-navigation.test.tsx`
- `examples/genealogy-service/tasks/FIX-02.json`

Основные компоненты: DocumentDeletionService, маршруты документов, repositories/lease fencing, адаптеры точного удаления файлов, dispatcher/maintenance CLI, миграция и bookkeeping models, Catalog/DeleteDocumentDialog/DocumentPage/OcrWorkspace и API-клиент.

## 3. Организация удаления

Перед реализацией изучены documents/pages/stored_files, artifact_versions/payloads, jobs/attempts/outbox, matching и relationship ledgers, search projections, сохранение оригиналов/JSON и worker protocol. Слепой cascade здесь недопустим: исходные журналы защищены RESTRICT и append-only triggers.

Удаление имеет две фазы:

1. В транзакции блокируются выбранный документ, его страницы и кандидатные file metadata. Из их действительных FK формируются точные множества зависимостей. Удаляются собственные страницы/архивное описание, OCR/extraction/correction payloads и версии, search projections, локальные matching/relationship записи, задания/попытки/outbox. История artifact parents удаляется от потомков к родителям. Иных документов и их fact/mention records план не касается.
2. В той же транзакции сохраняются точные задания очистки только для файлов, у которых не осталось ссылок. После commit адаптеры проверяют key/path, тип объекта, размер и SHA и удаляют конкретные original/JSON объекты. Глобального сканирования, удаления каталогов или очистки чужих сирот нет. Ошибка БД не затрагивает байты; ошибка FS оставляет durable journal и cleanup_pending.

Миграция 0009 добавляет document_deletions, document_purge_scope и pending_file_deletions. Исключение из DELETE immutability ограничено точными table/row capabilities текущей транзакции; они удаляются до commit. Все UPDATE guards сохранены, foreign keys не выключаются. После удаления остаётся только минимальный receipt: ID документа, actor ID и время, без OCR/источника. Триггер запрещает повторное использование удалённого ID.

## 4. Безопасность и фоновая работа

Аноним — 401, viewer — 403; researcher проверяется backend dependency и повторно по действующему User под блокировкой. Cookie-удаление требует CSRF. Как и раньше, каталог общий, без per-uploader ACL: роль researcher предоставляет права над каталогом; фиктивная новая ownership-модель не добавлялась.

Удаление, claim и publication используют один порядок document/page locks; SQLite получает writer lock вместо неработающего FOR UPDATE. После удаления job/outbox worker теряет lease: stale delivery не захватывается, heartbeat/publication отвергаются, finish возвращает false. ResultService проверяет существование документа до записи JSON. Имеющийся heartbeat/process cleanup отменяет собственную работу; API не завершает посторонние OS-процессы и не очищает Redis queues.

Общий файл сохраняется до исчезновения последней ссылки, включая конкурентное удаление двух документов. Против удаления чужого/подменённого файла работают reference recheck, file/per-key locks, валидация opaque key и контроль байтов. Упоминания/факты другого документа остаются с прежними ID и содержимым; match suggestion, привязанный к удалённому occurrence, отвязывается. Неоднозначный общий relationship run/evidence вызывает 409 и rollback; он не переписывается автоматически.

## 5. Переход к OCR

Стрелка получила подпись/tooltip «Просмотреть распознанный текст» и правильный encoded ID. Она открывает **существующий** `/documents/{id}#ocr`, прокручивая и переводя фокус к существующему OcrWorkspace. Название документа по-прежнему открывает обычную карточку. Новый viewer или маршрут не создавались. При незавершённом OCR показываются прежние состояние обработки/пустой OCR, при отсутствии документа — прежний ErrorBox.

## 6. Добавленные тесты

- 14 backend-сценариев на каждой DB-параметризации: успешное/повторное/параллельное удаление, 404, роль/аноним/CSRF, страницы и original/result blobs, search/OCR/генеалогическая история, сохранность другого документа/фактов и общего файла, queued/running job и поздний worker, DB rollback, durable FS retry, отказ общей ревизии, защита от чужого пути, конкурентная последняя ссылка.
- Frontend: подтверждение/отмена, viewer, ошибка без автоматического повтора, pending cleanup, обновление списка, корректный href/tooltip, cookie+CSRF DELETE, фактический OCR-viewer, незавершённый OCR и 404. Использованы действующие компоненты/router; только ScanViewer в навигационном unit-тесте заменён, поскольку JSDOM не реализует browser resize API. Реальный ScanViewer остаётся в сквозном workflow.
- Настоящие локальные FastAPI/API-client/UI сценарии: некорректная загрузка не создаёт документ, viewer не удаляет, подтверждение/отмена, восстановление cookie после remount, OCR arrow, удаление/повтор, logout и support mailto. Веса/production OCR не запускаются.
- Миграционные ожидания обновлены на 0009; сохранение прежних данных, metadata equality, внеоперационная immutability и PostgreSQL SQL generation проверяются существующим suite.

## 7. Выполненные проверки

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

Команды запускались через локальный проверочный Python 3.12.14 `.verification/fix01-venv` и установленный из lockfile frontend runtime. Песочница блокирует внутренний socketpair/loopback, поэтому соответствующие тесты выполнены через разрешённый запуск. Сеть тестами не использовалась. Результаты вложенных наборов не суммируются с полным suite.

## 8. Ограничения и оставшиеся действия

- Выделенные PostgreSQL/Redis endpoints не настроены. Повторные короткие подключения к 127.0.0.1:5432 и :6379 вне песочницы не установились; Docker/psql/redis-cli не найдены в PATH. Новая инфраструктура не поднималась. PostgreSQL-specific миграция/конкурентность и настоящий Redis/RQ остаются непроверенными; fakeredis/SQLite не заменяют эти проверки.
- Общая междокументная relationship-ревизия или зависимость от неё приводит к **409 и полному rollback**, сохраняя все данные. Автоматическое расцепление таких общих свидетельств, их переписывание и принудительное удаление не реализованы. Без отдельного согласованного механизма такой документ удалить нельзя; простое «отклонить связь» не обещает снятия этого ограничения.
- При недоступном хранилище, повреждении байтов/ключей, отказе прав или занятом Windows-файле физическая очистка может остаться pending. БД уже удалена, API/UI явно показывают это состояние. Повтор выполняют существующий dispatcher, повторный DELETE либо операторский bounded CLI; при постоянной ошибке требуется разбор оператором. Полное физическое стирание при cleanup_pending=true не утверждается.
- Production, настоящий HTTPS/Nginx, Docker runtime, реальные OCR-модели и поведение файловых volume на сервере не проверялись. В репозитории нет Nginx-конфигурации. Фоновая работа теряет право публикации сразу после commit, но уже начатые вычисления/скачивания могут завершить отмену или закрыть поток в пределах прежних heartbeat/timeout механизмов.
- Адрес поддержки и протокол mailto проверены автоматическими UI-тестами; запуск конкретного системного почтового приложения не выполнялся. Он зависит от настроенного обработчика на устройстве пользователя.
- Общий Prettier остаётся незелёным из-за исходного styles.css; этот файл не менялся в пакете.

Подробные эксплуатационные условия — `apps/api/docs/document-deletion.md`. Перед применением:

1. Получить code review удаления и миграции. На выделенных loopback PostgreSQL *_test и Redis DB 15 выполнить пропущенные интеграционные/конкурентные сценарии: claim/delete/publish, повторный DELETE, общие файлы, rollback и восстановление cleanup journal. Новую разрушительную ветку PostgreSQL нельзя считать проверенной только по SQLite и генерации SQL.
2. До применения схемы создать согласованный проверенный backup БД и обоих файловых хранилищ, остановить API/worker/dispatcher writers. В целевом backend-окружении явно выполнить `alembic upgrade head`; новая обязательная head — **0009_fix02_deletion**. Миграция не запускается приложением автоматически, downgrade отключён. Проверить права DB application role на новые таблицы и trigger function при отдельной роли мигратора.
3. Совместно обновить frontend/API/worker/dispatcher и проверить readiness по новой head. Обеспечить работу существующего dispatcher для cleanup intent; при необходимости оператор может выполнить `python -m genealogy_api.document_cleanup` (одна ограниченная партия). Не запускать эти команды против production в рамках этой задачи.
4. Проверить фактический ingress: frontend и /api на одном HTTPS origin, сохранение /api prefix, Cookie/Set-Cookie/X-Session-Mode/X-CSRF-Token, no-store, отсутствие cookie Domain rewriting и утечки секретов в логи. Если Nginx ограничивает методы, разрешить DELETE в существующем API location. AUTH_COOKIE_SECURE оставить true при HTTPS, включая HTTP upstream.
5. Выполнить браузерный HTTPS smoke: upload всех разрешённых форматов/отказ неверных, reload/reopen/смена сессии, CSRF-отказ, logout/replay/expiry, OCR-переход для готовой/неготовой страницы и 404, отмена/подтверждение удаления, активная задача и восстановление после рестарта. Отдельно проверить реальные OCR-профили и системный mailto handler.
6. Принять явное решение по ограничению общих междокументных свидетельств и по исходному style-check долгу styles.css. Без этого не выдавать пакет за безусловно принятый для всех классов документов.


## 9. Заключение

Функции FIX-02 и сохранность FIX-01 подтверждены запущенными локальными тестами; обнаруженных незакрытых критических ошибок в этих сценариях нет. Ветка `fix/ui-functional-improvements`, HEAD `7e3f0e201199d6a37acc5e2edd040524cfa07fd2`. Commit/push/merge/PR/deployment не выполнялись; Git-тесты использовали только временные локальные репозитории.

Изменения готовы к техническому ревью. **Безусловная готовность пакета к интеграции в main и production не заявляется** до проверки разрушительной ветки на настоящем PostgreSQL и принятия ограничений общих свидетельств/физической очистки. Принудительное удаление неоднозначных междокументных ревизий остаётся вне реализованного безопасного пути, а не скрытым успешным удалением.
