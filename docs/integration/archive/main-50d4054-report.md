# MAIN-INTEGRATION — итоговый отчёт

Это локальная итоговая квитанция, сформированная после Git-операций, чтобы указать фактический SHA и результат push. Она не входит в описанный merge-коммит. Подготовленные исходные изменения A/B/C опубликованы отдельно; локальный отчёт не меняет проверенный код.

## 1. Исходное состояние Git

Checkout: `C:/Users/PC/Desktop/WebApplication1/GenealogicalProject`, ветка `main`.
HEAD и ORIG_HEAD: `213439f517510311048a9d9a46afd58fdee11dde` (завершённые A-01.1–A-01.6 и B).
MERGE_HEAD: `9a8e09389ab6d8cd6bb06ea5bdf3be9febe87f1c`, источник `origin/devbridge/C/C-01`.
Слияние `--no-ff --no-commit` уже было начато пользователем; MERGE_MODE=no-ff. В индексе 51 файл, unmerged entries отсутствовали, unstaged/untracked файлов не было. Резервная ветка `backup/main-before-C` указывала на 213439f.

Никакого повторного merge, reset, rebase, cherry-pick, force push, удаления веток/резервных точек или переписывания истории не выполнялось. Исходное дерево индекса сохранено в `.verification/main-before.json`. Созданы дополнительные member contexts A-01-6/C-01 и локальный integration checkpoint; прежние .devbridge receipts/snapshots не сбрасывались и approvals не подделывались.

Начальный актуальный `git ls-remote` подтвердил GitHub main=`89d354ef63297f81ac24f8f22fe6a1607a16a122`, C=`9a8e093…`. Предварительный `push --dry-run` разрешил обычное fast-forward продвижение без публикации. Непосредственно перед реальным push удалённая история проверена снова.

## 2. Объединённые ветки и коммиты

- A/B: `main` / `integration/A-B`, исходная вершина `213439f`; история содержит A-01.1–A-01.6, `82dfeca` (A-01.4), объединение OCR `59c24da`, B-01/B-02 `04189a9`, OCR/extraction integration `c3d8e31`.
- C: `origin/devbridge/C/C-01`, последовательность `cd96809` (подготовка/нормализация), `c82a886` (поиск кандидатов/ранжирование), `9a8e093` (Backend-интеграция/решения/проверки).
- Проверено, что 213439f является предком 9a8e093 и все перечисленные C-коммиты включены в окончательную историю main. Cherry-pick или копирование кода вместо истории не применялись.

Финальный commit имеет два родителя в заданном порядке: 213439f и 9a8e093. Состав подготовленного пользователем дерева сохранён; конфликтов исходников не было. Отсутствие файловых конфликтов не использовалось как доказательство совместимости — выполнены проверки ниже.

## 3. Присутствующие компоненты A, B и C

| Компонент | Реализовано |
|---|---|
| A | Единственный FastAPI /api/v1; PostgreSQL/SQLAlchemy/Alembic; изображения и архивные реквизиты; immutable originals/JSON; RQ/transactional outbox/Worker/lease; Argon2id/Bearer; viewer/researcher; исправления/история/reprocess |
| B | Устанавливаемый genealogy-ocr, опциональные адаптеры; реально настроенный native Tesseract; genealogy-extraction с типизированными упоминаниями/фактами и точным происхождением |
| C-01 | Устанавливаемый genealogy-matching; подготовка записей/сохранение неопределённости, нормализация русских имён/вариантов, bounded blocking/ranking, explanations/contradictions, PostgreSQL projection, proposals/revisions, явные confirm/reject и история исследователя |
| DevBridge | Отдельный offline coordination package, исходники core и trusted devbridge.yaml не изменены |

C-01 не реализует алгоритмы родства, построение/визуализацию деревьев, физическое объединение персон, полноценный реестр Person, автоматический перенос решений на новые mention IDs или историческую идентификацию с измеренной точностью. Confirm/reject — решение по предложению, а не перенос/слияние исходных сущностей. `merge_performed=false`, person_id не назначается автоматически. `genealogy_status=matching_available`, но `pipeline_status=incomplete_module_c`.

## 4. Совместимость и исправленные проблемы

Создан новый отдельный `.verification/main-integration-venv`, Python 3.12. Существующие requirements-test.lock/runtime lock, benchmark requirements и локальные pyproject использованы совместно; установлены DevBridge, genealogy-api, genealogy-ocr, genealogy-extraction, genealogy-matching и лёгкие test deps. Bootstrap setuptools 80.9.0/wheel 0.45.1; системный Python не изменялся. Импорты всех пяти пакетов проверены также с `-I` из site-packages этого venv; `pip check` — без конфликтов. Версии зафиксированы в `.verification/main-environment.json`.

Первоначальные отсутствующие typer/genealogy_* были проблемой окружения, не дефектом кода. В текущей объединённой реализации несовместимостей, требующих правок A/B/C, не обнаружено. Ни один старый тест не удалён/отключён; не менялись DevBridge core, trusted configuration, shared contracts/lock и исходники 0001–0004. Проверен именно исходный подготовленный индекс из 51 файла, без дополнительных implementation changes.

Проверены зависимости: автономный C требует Pydantic; B adapter импортирует extraction явно/опционально, API объявляет matching и extraction, Dockerfile/CI устанавливают все локальные пакеты. OCR/runtime отделён от тестовой benchmark-инфраструктуры; тяжёлые neural runtimes/веса не устанавливались.

Matching routes включены в существующий document_access. Viewer читает cards/matches/revisions/history, researcher выполняет POST search/index/rank/decision. Клиентский reviewer_id запрещён; реальный reviewer берётся из проверенного Principal и проверяется по БД. Сохраняются document_id/page_id/source_id, image/text/extraction/artifact IDs и независимые SHA. Упоминания остаются раздельными; факты/цитаты/зависимости от точного OCR/correction сохраняются.

Новая текстовая версия не перезаписывает OCR. Проекции и пары помечаются неактуальными по версиям и source signature; повторный расчёт не отменяет confirmed/rejected. C предпочитает extraction текущего текста; legacy /structured может показывать последнюю опубликованную extraction как stale при позднем старом Worker. Это различие явно описано, версии доступны по точным URL; current обозначает свежесть, не историческую достоверность.

## 5. Результаты тестов

Выполнены последовательно: matching → extraction/review → OCR/benchmark → Backend → DevBridge → общие integration/e2e. Внутри последних групп pytest-xdist использует два изолированных test worker; Git-тесты обращаются только к временным локальным репозиториям, не к GitHub.

| Набор | Passed | Skipped | Failed/errors | Время XML, s |
|---|---:|---:|---:|---:|
| matching | 91 | 0 | 0 | 1.81 |
| extraction | 13 | 0 | 0 | 1.45 |
| ocr | 135 | 0 | 0 | 91.26 |
| benchmark | 35 | 0 | 0 | 14.27 |
| backend | 240 | 11 | 0 | 1214.95 |
| devbridge | 76 | 0 | 0 | 151.18 |
| integration | 58 | 0 | 0 | 935.70 |

Итого: **648 passed, 11 skipped, 0 failed/errors**. Root-набор охвачен полностью: extraction/review + OCR + DevBridge + integration/e2e = 317 tests; отдельные C и Backend добавлены сверху. Пропуски Backend относятся к SQLite-вариантам PostgreSQL locking/process/реального OCR/probe и отсутствию Windows symlink privilege; настоящий PostgreSQL/Redis/OCR не заменены успешным mock.

Ruff check и format --check прошли (228 файлов), `pip check` прошёл. Общие контракты — issues=[], trusted stub-demo — passed. Stub-demo — только архитектурная проверка, не доказательство реальной обработки. Подробности: `.verification/main-*.xml`, `main-*-command.json`. Нейронные model downloads не выполнялись; реальные эталоны/approval/quality labels не создавались.

## 6. PostgreSQL, Redis, HTTP и Docker

Реально использованы: PostgreSQL 18.6 on x86_64-windows, compiled by msvc-19.44.35229, 64-bit; Redis 7.0.15 в отдельном WSL-процессе на loopback; tesseract v5.5.3.20260724 и ранее подготовленные русские веса SHA-256 `e16e5e036cce1d9ec2b00063cf8b54472625b9e14d893a169e2b0dedeb4df225`. Новые одноразовые БД *_test и generated schemas, отдельные queue names/DB 15. Production, рабочие базы и системная установка Redis не затрагивались. Первая WSL попытка получила HCS_CONNECTION_TIMEOUT; обычный повтор запуска своего процесса прошёл, без terminate дистрибутива/перезапуска служб.

Дополнительно выполнена настоящая native HTTP цепочка: login → загрузка двух газетных JPEG → PostgreSQL/outbox → отдельные dispatcher и RQ SimpleWorker → установленный OCR CLI/Tesseract → extraction → PostgreSQL/JSON → C search/cards/persisted pairs → явное техническое reject → повторный ranking с сохранением решения. Найдены реальные OCR occurrences, без искусственного создания пары для smoke. Историческая идентичность этим техническим reject не оценивается.

Сохранены 4 OCR/extraction версии, 16 proposed упоминаний, 0 поддерживаемых явных фактов; проверены exact version IDs, source/image URLs и отсутствие person merge. После перезапуска API ID/контрольные суммы/байты совпали. Затем pg_dump восстановлен в новую отдельную БД, originals/results скопированы в новые каталоги: persisted versions и C history сохранились. Revoke-all-sessions сделал восстановленный старый token недействительным (401). Native evidence: `.verification/main-native-evidence.json` и `main-native-merged/`.

Docker CLI/Engine недоступны. **Docker build, Linux Worker/fork/SIGTERM, контейнерные volumes/restart и target PostgreSQL 17.6 / Redis 7.4.5 / Linux Tesseract не проверены**. Native Windows + WSL не выдаётся за Docker. На тестовой машине Docker последующая проверка описана в apps/api/docs/auth-operations.md и matching.md: отдельный project name, upgrade head, операторская учётная запись, настоящие Linux OCR resources, infra/verify_backend.py до/после restart. Нет утверждения о production-ready развёртывании.

## 7. Миграции и сохранность данных

`0001_a012 → 0002_a014 → 0003_a015 → 0004_a016 → 0005_c015` — единая цепочка, конечный head 0005_c015. SQLite и реальный PostgreSQL проверили fresh/repeat upgrade, metadata comparison, preservation старых users/documents/jobs/versions/payloads, constraints и append-only triggers. Старые 0001–0004 не изменены. 0005 добавляет matching_mentions/pages/records/keys и match_proposals/revisions/decisions; Person/relationship/tree таблиц нет. Matching history downgrade запрещён.

После upgrade старый каталог индексируется явно POST /api/v1/matches/index с проходом курсоров; миграция не выдумывает OCR/mentions и не переписывает исходные blobs. Публикация новых результатов обновляет projection в той же транзакции. Права/решения, stale, idempotency, late old extraction и исходные версии покрыты tests. Blob/DB agreement не называется распределённой атомарной транзакцией: ambiguous-commit orphan retention и ручная сверка остаются по A-01.6.

## 8. Финальный SHA main

**50d405459f0f001eee22e9c4c986c2a3a7ac7e06**

Merge message: `merge: integrate backend OCR and genealogy modules into main`.
Родители: `213439f517510311048a9d9a46afd58fdee11dde` и `9a8e09389ab6d8cd6bb06ea5bdf3be9febe87f1c`.
MERGE_HEAD после commit отсутствует, незавершённого слияния нет. Включение всех трёх C-коммитов и истории A/B перепроверено.

## 9. Результат push

Успешный обычный `git push origin main`, exit code 0.

Локальная main: `50d405459f0f001eee22e9c4c986c2a3a7ac7e06`.
origin/main: `50d405459f0f001eee22e9c4c986c2a3a7ac7e06`.
Свежий `git ls-remote origin refs/heads/main`: `50d405459f0f001eee22e9c4c986c2a3a7ac7e06`.

`git branch -a --no-merged main`:

```text
(пусто: все доступные local/origin refs объединены)
```

Обычная публикация не перезаписала чужую историю, force не использовался. Существующие branch/backup refs сохранены. Кэшированные remote refs не выдаются за все возможные удалённые ветки; проверены доступные ссылки и явно запрошенные main/C. До создания этой локальной квитанции рабочее дерево после публикации было чистым. Единственный новый локальный deliverable после push — этот отчёт с фактическим SHA/результатом операции.

## 10. Ограничения и границы приёмки

- Объединены завершённые A/B и C-01, но не весь генеалогический продукт. Родство, деревья, physical person merging и автоматический пересчёт связей отсутствуют.
- Нет подтверждённой исторической matching control set, 50-person sample и утверждённых CER/WER/precision/recall/MRR либо порога 75%. Synthetic tests и replay/inference — техническая проверка, не измерение исторической точности.
- Docker/Linux/production/TLS/edge policy не приняты. Каталог общий для authenticated viewer/researcher, без tenant/owner ACL. Доступность публичного домена не настраивалась.
- Bounded candidate pool до 200 и synthetic SQLite 100/1000 benchmark не доказывают production PostgreSQL throughput или все возможные состязания matching под высокой нагрузкой. Изменение источников в будущих API должно соблюдать page-lock policy.
- Structured legacy selection и preferred-current matching selection могут различаться; необходимо читать exact version/stale/current, а не считать latest публикацию подтверждённой истиной.
- Общие JSON contracts не менялись; локальные C DTOs/подготовленные модели и enum matching_available требуют учёта клиентом. OCR model attempts не смешиваются с Worker attempts, image/text/JSON checksums — разные значения.
- Formal DevBridge lifecycle/approvals не подделывались: contexts/checkpoint и свежие checks не означают автоматического закрытия старых задач или установления личности reviewer. Нет переноса .devbridge в GitHub.
- Полного оригинала ТЗ в репозитории не было; использованы доступные требования/архитектура и этапные отчёты. Неизвестные положения не считаются проверенными.

Тестовые процессы и PostgreSQL/Redis остановлены после проверок, данные в игнорируемой .verification сохранены для аудита. Ни production, ни существующие рабочие БД не изменены.

Подготовленные и вошедшие в merge 51 файла:

- `.github/workflows/ci.yml`
- `C-01.1-C-01.2-report.md`
- `C-01.3-C-01.4-report.md`
- `C-01.5-C-01.6-report.md`
- `examples/genealogy-service/apps/api/Dockerfile`
- `examples/genealogy-service/apps/api/README.md`
- `examples/genealogy-service/apps/api/docs/auth-operations.md`
- `examples/genealogy-service/apps/api/docs/database.md`
- `examples/genealogy-service/apps/api/docs/matching.md`
- `examples/genealogy-service/apps/api/docs/results.md`
- `examples/genealogy-service/apps/api/migrations/versions/0005_c015_matching.py`
- `examples/genealogy-service/apps/api/pyproject.toml`
- `examples/genealogy-service/apps/api/requirements.lock`
- `examples/genealogy-service/apps/api/src/genealogy_api/main.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/matching_models.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/models.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/repositories/health.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/routes/matches.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/schemas/matches.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/schemas/results.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/services/matches.py`
- `examples/genealogy-service/apps/api/src/genealogy_api/services/results.py`
- `examples/genealogy-service/apps/api/tests/test_app.py`
- `examples/genealogy-service/apps/api/tests/test_auth.py`
- `examples/genealogy-service/apps/api/tests/test_database.py`
- `examples/genealogy-service/apps/api/tests/test_matches.py`
- `examples/genealogy-service/apps/api/tests/test_results.py`
- `examples/genealogy-service/infra/verify_backend.py`
- `examples/genealogy-service/services/genealogy/README.md`
- `examples/genealogy-service/services/genealogy/benchmarks/c015/benchmark-sqlite-100.json`
- `examples/genealogy-service/services/genealogy/benchmarks/c015/benchmark-sqlite-1000.json`
- `examples/genealogy-service/services/genealogy/benchmarks/c015/historical-replay.json`
- `examples/genealogy-service/services/genealogy/benchmarks/c015/synthetic-demo.json`
- `examples/genealogy-service/services/genealogy/benchmarks/c015/verification.json`
- `examples/genealogy-service/services/genealogy/benchmarks/matching.py`
- `examples/genealogy-service/services/genealogy/benchmarks/results.json`
- `examples/genealogy-service/services/genealogy/pyproject.toml`
- `examples/genealogy-service/services/genealogy/src/genealogy_matching/__init__.py`
- `examples/genealogy-service/services/genealogy/src/genealogy_matching/adapters.py`
- `examples/genealogy-service/services/genealogy/src/genealogy_matching/candidates.py`
- `examples/genealogy-service/services/genealogy/src/genealogy_matching/evaluation.py`
- `examples/genealogy-service/services/genealogy/src/genealogy_matching/models.py`
- `examples/genealogy-service/services/genealogy/src/genealogy_matching/names.py`
- `examples/genealogy-service/services/genealogy/src/genealogy_matching/preparation.py`
- `examples/genealogy-service/services/genealogy/src/genealogy_matching/ranking.py`
- `examples/genealogy-service/services/genealogy/tests/conftest.py`
- `examples/genealogy-service/services/genealogy/tests/test_evaluation.py`
- `examples/genealogy-service/services/genealogy/tests/test_matching.py`
- `examples/genealogy-service/services/genealogy/tests/test_names.py`
- `examples/genealogy-service/services/genealogy/tests/test_records.py`
- `examples/genealogy-service/tasks/C-01.json`
