# Выпуск интеграции Backend + NLP: Central и вычислительные узлы

Команды предназначены для будущего согласованного тестового развёртывания. В этапе 3 серверы не изменялись. До закрытия ограничений [итогового отчёта](../../../integration-final-report.md) локальные тесты не дают разрешения на релиз.

## Состав и топология

Central сохраняет PostgreSQL 17, Redis/RQ, API, dispatcher, Worker и web из [существующего Compose](compose.yaml). API/Worker/dispatcher используют **один digest backend-образа** и согласованное окружение. Оригиналы — files_data, immutable JSON-версии — results_data. Hybrid-кеш теперь находится в PostgreSQL, нового файлового тома нет.

Edge завершает TLS и передаёт запросы Central по прежнему защищённому маршруту. OCR выполняется прежним профилем либо внутренним Gateway вычислительных узлов; токен OCR получает только Worker. Qwen остаётся отдельным внутренним llama.cpp endpoint. Сеть и ACL закрывают его от пользователей: текущий QwenClient не добавляет Bearer-токен.

Изменились Backend pipeline/queue/worker scope, управляемое удаление/TTL dispatcher, Hybrid, Reviewer/Resolver и формат результата. Принятые общие контракты, модель, веса и llama.cpp не менялись. Web-код интеграцией не меняется, но образ и API-типы проверяются совместно.

compose.qwen*.yaml содержит исторический шаблон 8B и opt-in профили. **Не используйте его для замены существующей Qwen3.8-27B.** До теста оператор фиксирует фактические alias, GGUF/checksum, quantization, digest/version/help прежнего runtime, tokenizer/template, CPU/RAM/GPU и slots. Эти сведения в локальной сессии не подтверждены.

## Конфигурация

Начните с защищённого env-файла стенда. Не печатайте полный compose config или env в общий журнал.

| Параметр | Default интеграции |
|---|---|
| NLP_EXTRACTION_ENABLED | false |
| NLP_EXTRACTION_MODE | standard |
| NLP_HYBRID_CACHE_ENABLED | false |
| NLP_HYBRID_MEMORY_ENABLED | false |
| NLP_MODEL_REVISION | пусто |
| HYBRID_MAX_MEMORY_ITEMS | 256 |
| HYBRID_MAX_MEMORY_CHARS | 900 |
| NLP_CACHE_MAX_ENTRIES | 128 |
| NLP_CACHE_MAX_BYTES | 1048576 |
| NLP_CACHE_TTL_SECONDS | 900 |
| NLP_PAGE_TIMEOUT_SECONDS | 180 |
| HYBRID_MAX_REVIEWS | 4 |
| HYBRID_MIN_BATCH_CHARS / HYBRID_MIN_BATCH_UNITS | 1000 / 8 |
| QWEN__REVIEW_MAX_CALLS / QWEN__REVIEW_RETRIES | 8 / 0 |

Любой reuse требует hybrid, доверенную область задания и непустую неизменяемую NLP_MODEL_REVISION/checksum существующих весов. Alias не заменяет checksum. Legacy jobs с NULL scope работают без reuse. Клиентский QWEN__REVIEW_CACHE_* не включает межзаданийный Reviewer-кеш Backend: provider-кеш отключён и очищается.

QWEN__URL/MODEL задаются фактическими прежними endpoint/alias 27B. Сохраняйте подтверждённые context/max_tokens/JSON mode и runtime. Клиент использует /apply-template, /tokenize и /v1/chat/completions. Не увеличивайте контекст/число Worker по одному шаблону профиля.

PROCESSING_TIMEOUT_SECONDS должен покрывать документ; WORKER_JOB_TIMEOUT_SECONDS больше него; WORKER_STOP_GRACE_PERIOD покрывает RQ. JOB_LEASE_SECONDS покрывает несколько heartbeat. Параллельность QwenClient ограничена на процесс, не глобально.

## Сборка

Команды Linux выполняются человеком на отдельном стенде из infra. Env содержит BACKEND_IMAGE/WEB_IMAGE, отдельные порты/тома и тестовые секреты.

~~~sh
export ISTOKI_PROJECT=istoki-integration-staging
export ISTOKI_ENV=/srv/istoki-test/protected/staging.env
dc() { docker compose -p "$ISTOKI_PROJECT" --env-file "$ISTOKI_ENV" -f compose.yaml -f compose.deploy.yaml "$@"; }
dc config --quiet
dc build --no-cache api web
dc images
dc run --rm --no-deps api python -m pip check
~~~

Backend использует requirements.lock и локальные пакеты; web — package-lock.json/npm ci. Для offline-сборки подготовьте базовые образы, APT, wheels/npm cache. В этапе 3 Docker build не выполнялся; настроенный pip-источник не предоставил закреплённые пакеты. Lock ради установки не менялся.

После успешной сборки запишите Git SHA, оба image digest, суммы lock, настройки без секретов, ревизии схемы и модели. Проверьте наличие Hybrid и reader ExtractionResult 1.0/1.1.

## Остановка и согласованный backup

Закройте записи, дождитесь активных jobs, затем остановите dispatcher/Worker/API с согласованным grace period. Не используйте down -v и не оставляйте одновременно старые и новые Worker.

~~~sh
dc stop dispatcher worker api
umask 077
export BACKUP_DIR=/srv/istoki-test/backups/pre-0015
mkdir -p "$BACKUP_DIR"
dc exec -T postgres sh -c 'exec pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > "$BACKUP_DIR/database.dump"
dc run --rm --no-deps --user 0 --entrypoint python -v "$BACKUP_DIR:/backup" api -c "import tarfile; t=tarfile.open('/backup/files.tar','x'); t.add('/data/files',arcname='files'); t.close(); t=tarfile.open('/backup/results.tar','x'); t.add('/data/results',arcname='results'); t.close()"
sha256sum "$BACKUP_DIR/database.dump" "$BACKUP_DIR/files.tar" "$BACKUP_DIR/results.tar"
~~~

БД и оба файловых тома должны относиться к одной остановленной точке. Сохраните UID/права, конфигурацию, image/model digest и исходные тома. Backup содержит приватные данные и хеши паролей. Используйте новый каталог: tar x не перезаписывает прежний backup; файл database.dump также не должен существовать заранее.

До обновления проверьте восстановление во второй набор **новых** томов с отдельными PostgreSQL/Redis/именем проекта. Сохраните решения после backup; restore их автоматически не переносит.

## Миграция 0015 и запуск

0015_nlp_reuse_scope добавляет nullable reuse_user_id и nlp_response_cache, не переписывает старые jobs. Downgrade запрещён. Сначала проверьте копию 0014, затем:

~~~sh
dc up -d --wait --no-build --pull never postgres redis
dc run --rm --no-deps --pull never api alembic current
dc run --rm --no-deps --pull never api alembic upgrade 0015_nlp_reuse_scope
dc run --rm --no-deps --pull never api alembic current
dc up -d --wait --no-build --pull never api web
dc run --rm --no-deps --pull never worker python -c 'from genealogy_api.config import Settings; from genealogy_api.pipeline import check_configuration; check_configuration(Settings())'
dc up -d --no-build --pull never dispatcher worker
dc ps
~~~

Ожидается current=0015_nlp_reuse_scope; readiness проверяет head и доступность БД/Redis. Проверяйте live/ready по приватному Central URL. Worker не имеет HTTP readiness: нужны процесс, heartbeat и одноразовый job.

Сначала NLP/reuse/автоматические producers выключены. Проверьте auth/CSRF, viewer/researcher, private/shared ACL, суммы оригиналов/результатов, историю и ручные решения. Далее включите PROCESSING_ENABLED и прежний handler. Для сохранённого текста genealogy_api.pipeline:process_extraction принимает kind=extraction; полный genealogy_api.pipeline:process требует корректного OCR. См. [Qwen-интеграцию](../apps/api/docs/qwen-integration.md).

## Постепенное включение и мониторинг

1. На изолированном корпусе standard с обоими reuse=false; Reviewer off/on.
2. Hybrid с обоими reuse=false: структурный OCR, batch/fallback, ошибки/лимиты.
3. Проверенная NLP_MODEL_REVISION, только кеш: cold/warm, изменение любой страницы, два пользователя, отмена/удаление.
4. Только память: многостраничный retry, неполный manifest, запрет фактов только из памяти.
5. Вместе кеш/память после A/B и infrastructure/restore drills. Каждый переход после drain/restart всех ролей. Пилотная область — отдельный стенд/очередь; нового per-user rollout флага нет.

Контролируйте failures/attempts/lease loss, deadline/timeouts, chat completion/preflight, latency, TTL dispatcher, RSS/VRAM/CPU и нагрузку OCR:

~~~sql
SELECT count(*) AS entries, coalesce(sum(size_bytes),0) AS payload_bytes,
       min(expires_at) AS first_expiry FROM nlp_response_cache;
SELECT pg_total_relation_size('nlp_response_cache');
SELECT status, count(*) FROM processing_jobs GROUP BY status;
~~~

Не логируйте payload, тексты и токены. size_bytes не включает таблицу/индексы. Квота действует на пользователя в документе; глобального лимита нет.

## Откат

Возврат старого образа до интеграции **не гарантирован** после схемы 0015 и артефактов 1.1: старые readiness/reader могут отказать.

Функциональный откат: закрыть записи, drain/stop; оставить совместимый образ со схемой 0015 и reader 1.0/1.1; выключить оба NLP_HYBRID_*; при необходимости standard, QWEN__REVIEW_MAX_CALLS=0 либо NLP_EXTRACTION_ENABLED=false. Перезапустить согласованные процессы, проверить историю/решения. Сохранить dispatcher для TTL: выключение флага не удаляет постоянные записи немедленно.

Точный возврат прежнего образа: только проверенный совместный restore БД + files_data + results_data до обновления в **новые** тома/отдельный Redis, сохранив текущие тома. Сначала согласовать сохранение/перенос данных и решений после backup, отозвать восстановленные сессии, проверить ACL/outbox/lease/суммы. Не выполнять downgrade или переписывание immutable артефактов.

[Команды стенда, модель и DevBridge](integration-verification.md). Общая схема edge/HTTPS остаётся в [deployment.md](deployment.md).
