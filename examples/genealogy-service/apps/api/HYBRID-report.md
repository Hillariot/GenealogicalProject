# Интеграция Hybrid NLP v3.2 — 2026-12-11

Ветка: `devbridge/A/HYBRID-INTEGRATION`. База: локальный `main`,
`49679da244a72d0d717c3562c97a303ac5cacdb9`.
Готовый Hybrid: `03dbd27e4b7bcf7f885374d7a63f2377b2478e28`,
ветка `devbridge/B/HYBRID-STRUCTURE`. Все исходники доступны локально; fetch не выполнялся.

## Реализовано

- Готовые adaptive/batch/single-record алгоритмы, structured OCR, Reviewer и интерфейсы
  reuse перенесены в штатный src-layout `genealogy_extraction.hybrid`.
- Изменения переноса: импорты, путь implementation_digest и Ruff-форматирование.
  Точка `_record_units()` перенесена из того же коммита. Новый NLP/OCR/алгоритм родства
  не разрабатывался. SHA исходных файлов перечислены в hybrid-provenance.json.
- Backend выбирает standard/hybrid конфигурацией; стандартный режим остаётся по умолчанию.
- Сохраняются text, OCR fragments/bbox, structure, source/document/page/input-version IDs.
  Повторная валидация DTO и сверка запроса защищают публикацию результата.
- Сохраняются штатные immutable-артефакты, нормализация, каталог, поиск, результаты API,
  исправления исследователя и защита доступа. Таблицы/миграции/REST/OpenAPI не изменены.
- Дедлайн страницы и отменяемое ожидание NLP предотвращают публикацию позднего ответа;
  отменённый клиент не начинает следующие вызовы complete. Сохраняются heartbeat,
  lease/fencing, outbox, backoff и повторное использование успешных страниц.
- В limitations сохраняются версия Hybrid и параметры для совместимости повторов.
- Обе конфигурации Compose передают одинаковые новые параметры. В root Compose
  доступны прежние тайм-ауты документа/RQ с неизменёнными значениями по умолчанию.
- Кеш и память готовы на уровне пакета, но Backend явно оставляет их выключенными.
  Бюджет готового Reviewer настраивается. Production-окружение не изменялось.

## Проверки

Использован существующий Python 3.12.10 из локального тестового venv соседнего worktree,
с PYTHONPATH на исходники текущей ветки. Зависимости не устанавливались в этот venv.
Тестовые PostgreSQL fixtures используют только явно заданную loopback-БД с суффиксом
`_test` и создают отдельные временные схемы. Обращений к реальной модели не было.

| Проверка | Результат |
|---|---|
| Исходные Hybrid и Qwen тесты | 134 passed |
| Новые Backend Hybrid тесты | 15 passed, включая PostgreSQL |
| Штатные Qwen Backend/pipeline regression | 33 passed |
| DevBridge `python -m pytest` | 300 passed, 11 skipped |
| `python -m ruff check .` | passed |
| `python -m ruff format --check .` | passed |
| Доверенный devbridge `stub-demo` | passed |
| `git diff --check` | passed |
| Офлайн-сборка wheel, отдельная установка и импорт | passed, 10 Hybrid-модулей в wheel |
| Полный Backend + extraction | 1041 passed, 53 skipped, 17 failed (все воспроизведены на базе) |

Команда полного набора: `python -m pytest examples/genealogy-service/apps/api/tests
examples/genealogy-service/services/extraction/tests -q --tb=short` (пути на одной строке).
Целевые новые проверки: `python -m pytest examples/genealogy-service/apps/api/tests/test_hybrid_backend.py -q`.
Корневые тесты сначала требовали добавить текущий recognition/src в PYTHONPATH, чтобы
не использовать старую установленную genealogy_ocr; после этого пройдены.
Пропуски DevBridge относятся к отсутствующим необязательным OCR-зависимостям/весам.

## Сбои полного набора, воспроизведённые на базе

Те же 17 тестов выполнены с неизменёнными исходниками Backend/extraction из
49679da (временный экспорт Git, без checkout/merge): **17 failed за 20.18 s**.
Список полностью совпал. Изменения Hybrid новых сбоев в этом прогоне не добавили.
Два дополнительных PostgreSQL-варианта новых Hybrid-тестов проверены отдельным
прогоном (15 passed). Полный набор в текущем окружении остаётся красным.

Причины:
- 14 OpenList/privacy/import/review сценариев: отсутствует `mwparserfromhell`,
  уже указанный в runtime lock и extra parsing. Зависимости окружения не изменялись.
- `test_document_deletion` на PostgreSQL: триггер запрещает повторный document ID,
  но тест ожидает другой класс SQLAlchemy-исключения (`ProgrammingError` вместо
  ожидаемого `IntegrityError`).
- `test_fix01` на PostgreSQL: повторный TestClient получает 503, лог содержит
  `Database operation unavailable (InterfaceError)`; также воспроизводится на базе.
- `test_search_index` на PostgreSQL: тест вставляет текущую ORM-модель в старую
  схему миграции, где ещё нет столбца `documents.visibility`.

Это оставшиеся проблемы исходного кода/окружения, а не исправления этой интеграции.
Реальный прогон модели, Docker и устранение этих проблем остаются отдельной работой.
Точные падающие узлы:

- `examples/genealogy-service/apps/api/tests/test_document_deletion.py::test_delete_pages_originals_and_repeat_without_touching_other_document[postgres]`
- `examples/genealogy-service/apps/api/tests/test_document_privacy.py::test_openlist_import_and_receipt_inherit_private_source_access[sqlite]`
- `examples/genealogy-service/apps/api/tests/test_document_privacy.py::test_openlist_import_and_receipt_inherit_private_source_access[postgres]`
- `examples/genealogy-service/apps/api/tests/test_fix01.py::test_cookie_restores_in_fresh_client_and_logout_revokes_replay[postgres]`
- `examples/genealogy-service/apps/api/tests/test_openlist_imports.py::test_imports_only_selected_fact_into_existing_index[sqlite]`
- `examples/genealogy-service/apps/api/tests/test_openlist_imports.py::test_rejects_unconfirmed_decision_and_viewer[sqlite]`
- `examples/genealogy-service/apps/api/tests/test_openlist_imports.py::test_retries_and_repeat_selection_do_not_duplicate_evidence[sqlite]`
- `examples/genealogy-service/apps/api/tests/test_openlist_imports.py::test_preserves_primary_source_uncertainty_and_conflicting_evidence[sqlite]`
- `examples/genealogy-service/apps/api/tests/test_openlist_imports.py::test_rejects_new_upstream_revision_after_preview[sqlite]`
- `examples/genealogy-service/apps/api/tests/test_openlist_imports.py::test_storage_failure_rolls_back_document_facts_and_receipt[sqlite]`
- `examples/genealogy-service/apps/api/tests/test_openlist_integration.py::test_advanced_search_returns_ranked_candidates_and_sources[sqlite]`
- `examples/genealogy-service/apps/api/tests/test_openlist_integration.py::test_get_historical_card_at_requested_revision[sqlite]`
- `examples/genealogy-service/apps/api/tests/test_openlist_integration.py::test_call_budget_returns_partial_search[sqlite]`
- `examples/genealogy-service/apps/api/tests/test_openlist_reviews.py::test_confirm_records_exact_provenance_and_is_idempotent[sqlite]`
- `examples/genealogy-service/apps/api/tests/test_openlist_reviews.py::test_reject_and_reopen_append_history_and_require_latest_predecessor[sqlite]`
- `examples/genealogy-service/apps/api/tests/test_openlist_reviews.py::test_history_survives_local_document_deletion[sqlite]`
- `examples/genealogy-service/apps/api/tests/test_search_index.py::test_upgrade_from_previous_head_preserves_data[postgres]`

## Версии и документация

Фактические версии venv совпали с runtime lock:
FastAPI 0.162.0, Pydantic 2.14.3, SQLAlchemy 2.0.57, RQ 2.12.0,
Redis client 8.1.0, HTTPX 0.28.1, pydantic-settings 2.16.2.
Проверки: pytest 9.2.0, Ruff 0.17.4.

Context7 использован до реализации:
- Pydantic: запрошена 2.14.3, выдана [документация 2.14.1](https://github.com/pydantic/pydantic/blob/v2.14.1/docs/concepts/validators.md).
- RQ: запрошена 2.12.0, выдана [документация v2.12](https://github.com/rq/rq/blob/v2.12/docs/docs/results.md).
- FastAPI: для 0.162.0 точной версии в индексе нет; выдана [текущая документация response models](https://fastapi.tiangolo.com/tutorial/response-model/).

Для несовпадающих версий использованы имеющиеся локальные API/исходники и тесты.
SQLAlchemy использован через прежнее хранилище без новых SQLAlchemy API; проверены
локальные исходники 2.0.57, схемы/транзакции не менялись. Context7 SQLAlchemy отдельно
не запрашивался. Общий devbridge.yaml и принятые контракты не менялись. Контексты EXT-06,
EXT-10-3 и snapshots созданы локально; .devbridge не входит в изменения Git.

## Ограничения и развёртывание

[Инструкция включения, настройки дедлайнов и возврата в standard](docs/hybrid-nlp.md).
Перед rollout оператор собирает существующий backend-образ, задаёт `NLP_EXTRACTION_MODE=hybrid`
вместе с прежними флагами обработки и QWEN__*, затем пересоздаёт api/worker/dispatcher.
Для отката — standard и пересоздание тех же процессов. Миграция БД не требуется.
Действующие jobs сначала следует завершить; результаты сохраняются в истории.

Реальная Qwen3.8, точность на исторических документах и Docker runtime в этой сессии
не проверялись. Wheel проверен, сборка/запуск Docker не выполнялись. Активный HTTP-запрос
не прерывается мгновенно и остаётся ограничен HTTP-тайм-аутами клиента; поздняя публикация
запрещена. Сохраняется прежнее ограничение Qwen: автоматический relationships-stage
не включается для его результатов; явные анализ/review доступны. Межстраничная
контекстная память/постоянный кеш в Backend требуют отдельной интеграции с owner_id,
снимком документа, ревизией модели и политикой приватности/удаления кеша.
Commit, push, merge и production deployment не выполнялись.

## Изменённые файлы

- `compose.yaml`
- `examples/genealogy-service/apps/api/HYBRID-report.md`
- `examples/genealogy-service/apps/api/README.md`
- `examples/genealogy-service/apps/api/docs/hybrid-nlp.md`
- `examples/genealogy-service/apps/api/src/genealogy_api/config.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/pipeline.py`
- `examples/genealogy-service/apps/api/tests/fixtures/hybrid-structured.json`
- `examples/genealogy-service/apps/api/tests/test_hybrid_backend.py`
- `examples/genealogy-service/infra/compose.yaml`
- `examples/genealogy-service/services/extraction/README.md`
- `examples/genealogy-service/services/extraction/hybrid-provenance.json`
- `examples/genealogy-service/services/extraction/src/genealogy_extraction/hybrid/__init__.py`
- `examples/genealogy-service/services/extraction/src/genealogy_extraction/hybrid/context_memory.py`
- `examples/genealogy-service/services/extraction/src/genealogy_extraction/hybrid/hybrid_adaptive.py`
- `examples/genealogy-service/services/extraction/src/genealogy_extraction/hybrid/hybrid_batch.py`
- `examples/genealogy-service/services/extraction/src/genealogy_extraction/hybrid/hybrid_extractor.py`
- `examples/genealogy-service/services/extraction/src/genealogy_extraction/hybrid/hybrid_prompts.py`
- `examples/genealogy-service/services/extraction/src/genealogy_extraction/hybrid/hybrid_reuse.py`
- `examples/genealogy-service/services/extraction/src/genealogy_extraction/hybrid/hybrid_reviewer.py`
- `examples/genealogy-service/services/extraction/src/genealogy_extraction/hybrid/hybrid_structure.py`
- `examples/genealogy-service/services/extraction/src/genealogy_extraction/hybrid/hybrid_v3.py`
- `examples/genealogy-service/services/extraction/src/genealogy_extraction/qwen_extraction.py`
- `examples/genealogy-service/services/extraction/tests/test_hybrid.py`
- `examples/genealogy-service/services/extraction/tests/test_hybrid_adaptive.py`
- `examples/genealogy-service/services/extraction/tests/test_hybrid_ocr.py`
- `examples/genealogy-service/services/extraction/tests/test_hybrid_reuse.py`
- `examples/genealogy-service/services/extraction/tests/test_hybrid_structure.py`
- `examples/genealogy-service/services/extraction/tests/test_hybrid_v3.py`
