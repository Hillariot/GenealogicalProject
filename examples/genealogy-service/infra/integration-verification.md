# Стенд итоговой проверки Backend + NLP

Команды подготовлены для оператора; наличие инструкции не означает выполненного PostgreSQL/Redis/Docker/GPU-прогона. Используйте непродуктивные копии/синтетические документы и отдельные тома.

## Локальные команды и окружение

Из корня в PowerShell:

~~~powershell
$stage3Python = '.\.verification\stage2\runtime\Scripts\python.exe'
& $stage3Python -B -m pytest tests
& $stage3Python -B -m pytest examples/genealogy-service/apps/api/tests
& $stage3Python -B -m pytest examples/genealogy-service/services/extraction/tests
& $stage3Python -B -m pytest examples/genealogy-service/services/recognition/tests
& $stage3Python -B -m pytest examples/genealogy-service/integrations/openlist/tests
& $stage3Python -B -m pytest examples/genealogy-service/infra/tests
& $stage3Python -B -m ruff check .
& $stage3Python -B -m ruff format --check .
& $stage3Python -B examples/genealogy-service/apps/web/scripts/export_openapi.py --check
~~~

В этой Windows-песочнице реальные hardlink/атомарные файловые тесты требуют разрешённого локального файлового доступа и короткого basetemp. Не ослабляйте тесты в ответ на PermissionError.

Для сервисных integration-тестов добавьте apps/api/tests в PYTHONPATH. Genealogy полностью требует legacy extra extraction (Natasha/Yargy): без него два модуля дают collection error. Search проверяет установленный wheel в subprocess -I: один .pth на checkout недостаточен. В этапе 3 Search wheel собран offline и установлен в отдельную .verification/stage3/package-env; stage2/runtime сохранён.

Для воспроизводимого Linux-окружения с заранее подготовленными wheels:

~~~sh
python3.12 -m venv .verification/release-env
. .verification/release-env/bin/activate
python -m pip install --no-index --find-links /srv/test-wheelhouse -r examples/genealogy-service/apps/api/requirements.lock -r examples/genealogy-service/apps/api/requirements-test.lock
python -m pip install --no-index --no-build-isolation --find-links /srv/test-wheelhouse -c examples/genealogy-service/apps/api/requirements.lock ./examples/genealogy-service/services/recognition ./examples/genealogy-service/services/extraction ./examples/genealogy-service/services/genealogy ./examples/genealogy-service/services/search './examples/genealogy-service/integrations/openlist[mediawiki,parsing]' ./examples/genealogy-service/apps/api
python -m pip check
export PYTHONPATH="$PWD/examples/genealogy-service/apps/api/tests"
python -m pytest examples/genealogy-service/services/search/tests examples/genealogy-service/services/search/integration
~~~

Legacy extra нужен отдельно для старых Genealogy/Extraction тестов; это не замена production Qwen. Подготовьте его wheels по extraction/pyproject.toml и проверьте совместимость отдельно. Не меняйте deployment lock на доступные версии без анализа.

Frontend: Node >=22.12, package-lock.json. При наличии npm выполните npm ci --offline --cache /srv/test-npm-cache, npm run build, npm test -- --maxWorkers=2, npm run test:backend, npm run test:workflow. WEB_TEST_PYTHON — абсолютный путь к среде с Uvicorn. API export проверяется --check; openapi-typescript генерируется во временный файл и сравнивается с src/api/schema.d.ts.

## Одноразовые PostgreSQL и Redis

Bash на Linux, заранее одобренные образы. Убедитесь, что тестовые имена/порты свободны. POSTGRES_PASSWORD — отдельный тестовый пароль из букв/цифр, не production.

~~~sh
export POSTGRES_USER=genealogy
export POSTGRES_DB=genealogy_integration_test
read -r -s -p 'Disposable test PostgreSQL password: ' POSTGRES_PASSWORD
export POSTGRES_PASSWORD
docker run -d --name istoki-stage3-postgres --env POSTGRES_USER --env POSTGRES_DB --env POSTGRES_PASSWORD -p 127.0.0.1:55433:5432 postgres:17.6-bookworm
docker run -d --name istoki-stage3-redis -p 127.0.0.1:56380:6379 redis:7.4.5-bookworm redis-server --appendonly yes
docker exec istoki-stage3-postgres pg_isready -U genealogy -d genealogy_integration_test
docker exec istoki-stage3-redis redis-cli ping
export GENEALOGY_TEST_POSTGRES_URL="postgresql+psycopg://genealogy:$POSTGRES_PASSWORD@127.0.0.1:55433/genealogy_integration_test"
export GENEALOGY_TEST_REDIS_URL=redis://127.0.0.1:56380/15
export GENEALOGY_WEB_TEST_POSTGRES_URL="$GENEALOGY_TEST_POSTGRES_URL"
export PYTHONPATH="$PWD/examples/genealogy-service/apps/api/tests"
python -m pytest examples/genealogy-service/apps/api/tests/test_database.py examples/genealogy-service/apps/api/tests/test_privacy_migrations.py examples/genealogy-service/apps/api/tests/test_nlp_reuse_scope.py examples/genealogy-service/apps/api/tests/test_hybrid_backend.py --junitxml=postgres-cache.xml
python -m pytest examples/genealogy-service/apps/api/tests/test_queue.py examples/genealogy-service/apps/api/tests/test_document_deletion.py examples/genealogy-service/apps/api/tests/test_docx_heartbeat.py examples/genealogy-service/apps/api/tests/test_results.py --junitxml=redis-worker.xml
python -m pytest examples/genealogy-service/apps/api/tests
python -m pytest examples/genealogy-service/services/genealogy/integration examples/genealogy-service/services/search/integration
~~~

Fixtures принимают только явный loopback URL с именем БД *_test и создают случайные схемы. pg_isready/ping не заменяют pytest и проверку отсутствия инфраструктурных skips. SQLite/FakeRedis-варианты учитывайте отдельно. RQ process tests запускать на поддерживаемом Linux; skip на Windows не является успешным RQ-прогоном.

test_0015_upgrade_from_0014_retains_legacy_job_without_reuse явно проверяет 0014→0015, NULL scope и сохранение job. Остальные миграционные проверки включают fresh head/metadata parity/старые данные. Warm cache, изоляция и две гонки поздней записи имеют PostgreSQL-варианты. После тестов проверьте cleanup случайных схем.

### Дополнительный multi-worker drill

1. Создать private документ Alice и shared документ Alice/Bob с двумя сохранёнными страницами, включить отдельную тестовую очередь, оба reuse-флага и immutable revision.
2. Запустить два Worker: dc up -d --no-deps --scale worker=2 worker. Дважды доставить одно outbox-событие: одна действующая lease, без дублирования результатов и изменения ручного решения.
3. В тестовой Qwen-прокси/заглушке задержать возврат страницы после генерации. Отменить job, затем отпустить ответ. Повторить с удалением документа: после обоих Worker нет кеша удалённого документа и новых артефактов отменённой попытки. Старые успешные страницы до отмены сохраняются.
4. Обратный порядок: сначала законный commit кеша, затем отмена. Ранее записанный кеш до TTL не является поздней записью; удаление документа обязано удалить его транзакционно.
5. Убить только тестовый Worker при lease, дождаться expiry/recovery/redelivery. Поздний результат старого execution_token не публикуется.
6. Во время shared обработки сделать документ private другого владельца и отдельно отозвать Alice; следующая snapshot/commit отключает reuse. Bob не читает Alice-кеш даже пока документ shared.
7. Зафиксировать SQL-счётчики, job/attempt correlation, подтверждённые commit/lease события и тайм-ауты без приватного payload. Sleep не доказывает блокировку. Failure injection не является измерением качества реальной модели.

## Docker, readiness и backup/restore

Используйте [инструкцию выпуска](integration-release.md) с отдельным проектом/env. Выполните config --quiet, чистую build api web, pip check в образе, старт БД/Redis, миграцию 0015, api/web, затем dispatcher/worker. Запишите digest/lock SHA.

Проверьте 200 live/ready, отказ readiness на копии 0014, роли/CSRF/private/shared, immutable results и оба cache-флага false. Создайте документ, ручное решение и известные SHA оригинала/JSON. Перезапустите контейнеры с теми же томами; данные должны совпасть.

Сделайте quiescent backup согласно инструкции выпуска. Во втором имени проекта с **новыми томами** поднимите только БД/Redis и восстановите БД/файлы. rc ниже — функция dc с другим проектом/портами/env и уже запущенным новым postgres:

~~~sh
rc cp "$BACKUP_DIR/database.dump" postgres:/tmp/integration.dump
rc exec -T postgres sh -c 'exec pg_restore --exit-on-error --no-owner -U "$POSTGRES_USER" -d "$POSTGRES_DB" /tmp/integration.dump'
rc run --rm --no-deps --user 0 --entrypoint python -v "$BACKUP_DIR:/backup:ro" api -c "import tarfile; t=tarfile.open('/backup/files.tar'); t.extractall('/data',filter='data'); t.close(); t=tarfile.open('/backup/results.tar'); t.extractall('/data',filter='data'); t.close()"
rc run --rm --no-deps api python -m genealogy_api.users revoke-all-sessions
rc up -d --wait --no-build api web
~~~

Предварительно проверить собственные архивы по SHA, пустоту новых томов, отсутствие Worker и UID 10001/права файлов. Затем проверить версии/решения/ACL, ссылки на файлы, orphan reconciliation и outbox/lease recovery; только после этого dispatcher/worker. Этот drill локально не выполнен.

## Сравнительная проверка существующей Qwen3.8-27B

Только неизменённые прежние веса/runtime на **непродуктивном экземпляре**. Если доступен лишь production endpoint, тест не запускается. Оператор фиксирует фактические alias/checksum, build/version llama.cpp, slots, аппаратуру, source/image SHA. Фактический alias 27B из репозитория неизвестен.

services/extraction/experiment/backend_nlp_matrix.py использует существующие load_cases/evaluate, QwenClient, AdaptiveHybridExtractor и доказательства. По умолчанию печатает план без сети/файлов:

~~~sh
python examples/genealogy-service/services/extraction/experiment/backend_nlp_matrix.py --model "$EXISTING_QWEN_ALIAS" --model-revision "$EXISTING_WEIGHT_SHA256"
~~~

Матрица: standard Reviewer off/on; hybrid Reviewer off/on × cache off/on × memory off/on — десять сочетаний. Standard не поддерживает Backend reuse. Реальное выполнение требует --execute и loopback endpoint/tunnel к отдельному тестовому экземпляру:

~~~sh
python examples/genealogy-service/services/extraction/experiment/backend_nlp_matrix.py --execute --qwen-url http://127.0.0.1:18080 --model "$EXISTING_QWEN_ALIAS" --model-revision "$EXISTING_WEIGHT_SHA256" --mode standard --review-calls 0 --repeats 3 --output .verification/model-ab/standard-review-off
python examples/genealogy-service/services/extraction/experiment/backend_nlp_matrix.py --execute --qwen-url http://127.0.0.1:18080 --model "$EXISTING_QWEN_ALIAS" --model-revision "$EXISTING_WEIGHT_SHA256" --mode hybrid --review-calls 8 --cache --memory --repeats 3 --output .verification/model-ab/hybrid-review-cache-memory
~~~

Выполните остальные восемь сочетаний из плана, каждый в новом процессе/новом каталоге. Каталог не перезаписывается. Первый проход — холодный application-cache, следующие — тёплый либо uncached control. Это не очистка KV/OS/GPU-кеша сервера. QwenClient ReviewCache отключён. Повторите последовательность в обратном порядке, исключите другую нагрузку или запишите её.

Сохраняются manifest (executed=false до полного окончания), results-N и measurements: качество, время, физические HTTP-пути включая retries, количество completion, diagnostics и peak RSS. Ошибка прерывает прогон; частичный файл не считается завершённым измерением. review_calls — только дополнительные completion. GPU-ресурсы собираются отдельно, gpu_resources остаётся null.

На вычислительном узле, не меняя runtime:

~~~sh
nvidia-smi --query-gpu=timestamp,index,uuid,utilization.gpu,utilization.memory,memory.used,power.draw --format=csv -l 1 > gpu.csv
docker stats --no-stream "$TEST_MODEL_CONTAINER"
~~~

Начните sampling до клиента, остановите после и сопоставьте временные метки. На CPU используйте OS/cgroup мониторинг. RSS клиента не является памятью сервера/GPU. В этапе 3 команды и модель не запускались.

### Эталоны и границы измерений

kozlovka-gold.json содержит ручную разметку фрагментов, expected mentions/facts и checksum исходного DOCX. При наличии оригинала передайте --source-docx с соответствующим файлом. Без оригинала source_docx_verified=false. reference_summary сохраняет исключения эталонных значений, не поддержанных excerpt.

Gold-фрагменты — ordered excerpts, **не настоящие страницы с OCR-геометрией**. Precision/recall/F1 относятся к этому coverage. Дополнительно используйте tests/ocr_benchmark/references/newspaper_01..05.txt с OCR outcome из docs/ocr/b02/real и тестовыми сканами из каталога OCR benchmark. Не выдумывайте разметку генеалогических фактов для транскрипций: цитаты/границы/ложные факты проверяет исследователь, эталон фиксируется до сравнения.

Matrix использует standalone Hybrid LocalStorage и документную сессию. Он **не проверяет управляемый DB-кеш Backend**. Для каждого принятого сочетания повторите многостраничный сценарий через настоящий тестовый Backend:

- Внести одинаковый проверенный текст/страницы один раз; сохранить version IDs, источник, решения и суммы.
- Под одним researcher отправить POST /api/v1/documents/{id}/process с kind=extraction, дождаться GET /api/v1/jobs/{id}; сохранить immutable results и физические счётчики endpoint за job.
- Для warm cache отправить **новое** extraction-задание с теми же inputs; повторная доставка завершённого job проверяет очередь, а не кеш.
- Повторить с другим researcher shared документа, другим документом, изменением страницы и только заявленной revision (без замены весов); проверить отсутствие неположенного reuse.
- Проверить partial failure/retry, успешные страницы/решения и запрет фактов только из памяти.
- Сравнить семантику: одна телеметрия не создаёт версию; новые проверенные факты могут создать версию. При физическом лимите warm cache позволяет проверить больше записей — отдельно учитывайте покрытие Reviewer.
- После удаления нет кешей всех пользователей документа; другой документ остаётся.

Критерии согласуются до измерений: нет недоказанных фактов, утечки, дублирования и изменений решений; физический лимит соблюдён. Quality/latency/VRAM сравнивают с фиксированной baseline; пороги не выводят из mock-тестов.

## Формальная приёмка DevBridge

Подтверждено кодом:

- Workspace сравнивает всю папку с путями одной задачи. Узкие EXT-06/EXT-10-2 не покрывают объединённый diff.
- GitAdapter.discover требует .git непосредственно в project root и равенство git --show-toplevel этому root. Вложенный examples/genealogy-service преднамеренно не считается Git root. Вложенный git init/ссылка не решают приёмку.

Минимальное предложение **для отдельного согласования**: интеграционный координационный проект в существующем внешнем Git root, отдельная задача и prefixed paths examples/genealogy-service/…, охватывающие фактический diff. Нынешний адаптер работает без изменения ядра/вложенного Git. Нужен согласованный доверенный root-level devbridge.yaml и область интегратора/участников; здесь они не создавались.

После согласования:

1. Зафиксировать base 49679da… и окончательный head, SHA-256 общих ресурсов, владельцев, task paths/checks. A/B/C рассматривают реальные изменения своих областей.
2. Создать свежую локальную .devbridge историю внешнего проекта, согласовать checkpoint/baseline до snapshot и integration cycle; историю коллег не копировать.
3. Выполнить context/snapshot/check, contracts/trusted checks на точном head; git record-task/readiness в действительном Git root.
4. Сохранить реальные approvals/review; IDs/receipts не доказывают личность и не заменяют внешнее review.

Альтернатива требует отдельной согласованной поддержки subdirectory→Git root в ядре; она не реализована и не используется как обход. Старые failures не помечены passed, команды pytest не добавлены молча в доверенный YAML.
