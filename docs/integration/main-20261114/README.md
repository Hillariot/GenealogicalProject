# MAIN-INTEGRATION: происхождение и проверка

Основа — main ac840de и результаты A-03: каталог A-03.1, карточки/решения A-03.2,
дерево A-03.3. Включены OCR-01 и последовательность OCR-02…OCR-08; C-02 уже
находился в исходном main. История исходных веток сохранена. Полный перечень
путей, точные SHA и SHA-256 незакоммиченных исходников: `provenance.json`.

Маршруты каталога, карточки, проверки совпадения и lazy-дерева согласованы.
Каталог упоминаний не назначает идентичность по ФИО; решения не сливают персон.
Алгоритмы OCR, matching и inference сохранены. Единая цепочка миграций 0001…0007.
OpenAPI экспортируется существующим скриптом из реального FastAPI; snapshot
и TypeScript обновлены вместе. Для Windows-тестов завершение дочернего Python
сервера выполняется для всего собственного дерева процессов.

## Доверенная конфигурация

Исходная рабочая папка содержала дополнение devbridge.yaml с web-проверками.
По AGENTS.md изменение требует общего согласования. Оно полностью сохранено
в `devbridge-checks.proposed.yaml`, но действующий devbridge.yaml остаётся
побайтно равным исходному main. Подтверждения A/B/C не создавались.

## Доказательства

Итоговый `MAIN-INTEGRATION-report.md` формируется локально после Git-операций,
чтобы содержать фактический финальный SHA main. Логи, JUnit, исходные снимки
и состояние одноразовой инфраструктуры находятся в игнорируемой
`.verification/main-integration-20261114`. Предыдущий отчёт сохранён в
`../archive/main-50d4054-report.md`; его результаты не выдаются за новые проверки.

Проверки: root pytest, Backend pytest (SQLite и отдельные PostgreSQL schemas),
библиотека genealogy, Vitest, TypeScript, production build, Ruff check/format,
OpenAPI drift, contracts, stub-demo и workspace check. Точные результаты,
пропуски, ограничения и статус публикации перечисляются в итоговом отчёте.
Историческая точность и production deployment не являются результатом тестов
на синтетических данных; модели и рабочие базы не входят в исходный код.


## Public API documentation

The deployment factory now explicitly disables docs_url, redoc_url, openapi_url
and swagger_ui_oauth2_redirect_url. Internal app.openapi() and the existing
OpenAPI/TypeScript exporter remain available. Tests use internal schemas or the
locally generated snapshot; the existing API/authentication routes are retained.
The local audit report records real Uvicorn HTTP 404 checks and the Docker CMD
factory regression. No proxy-only block or alternative public schema route was added.

## Test execution on Windows

Cold Python imports were measured at 86 seconds on this host. Fixture startup
and subprocess deadlines are bounded accordingly. Fixture subprocess commands
run asynchronously so Node can service HTTP socket events; owned process trees
are stopped on Windows. Testing Library uses bounded asynchronous waits, and
navigation assertions name the link rather than a shared decorative symbol.
Assertions, data and user access restrictions are preserved. Failed whole-suite
Vitest worker starts are recorded; affected files are rerun in separate processes
with ordinary isolation. The aggregate lists every file and all 100 test cases.
