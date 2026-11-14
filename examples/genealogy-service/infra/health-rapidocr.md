# Health readiness и подготовка RapidOCR для Central

Дата: 14 ноября 2026. Изменения локальные. Деплой, миграции серверной БД,
commit/push/PR и операции с работающими контейнерами не выполнялись.

## Что изменено

- `apps/api/src/genealogy_api/repositories/health.py`: ожидаемые ревизии берутся
  из `ScriptDirectory.get_heads()` поставленного графа Alembic. Сравниваются все
  строки `alembic_version`, включая случай нескольких heads. Старый, неизвестный,
  пустой или неполный набор не готов. Недоступная таблица/БД/граф также дают 503.
  `env.py` не выполняется, миграции не запускаются. Граф кэшируется на срок жизни
  репозитория; при обновлении образа процесс должен быть перезапущен.
- `apps/api/src/genealogy_api/config.py`: `ALEMBIC_CONFIG_PATH` указывает на
  поставленный `alembic.ini`. В checkout значение вычисляется от файла настроек,
  в Docker явно задано `/app/alembic.ini`; оно не зависит от текущей папки процесса.
  Для установки wheel вне Docker оператор должен задать путь к графу своего релиза.
- `apps/api/Dockerfile`: исходники, миграции и установленные Python-пакеты доступны
  для чтения/обхода пользователю `api` (UID 10001). Права записи на код не выдаются.
  Дополнительный target `rapidocr` ставит существующий extra recognition и CPU-библиотеки.
  Последний/default target остаётся Tesseract. Обе сборки сохраняют Tesseract.
- `infra/compose.rapidocr.yaml`: опциональный overlay меняет сборку и OCR-настройки
  только Worker. PostgreSQL, Redis, Nginx, API/dispatcher и базовый Compose не меняются.
  По умолчанию в overlay выбран `print-cpu-pilot`; RapidOCR включается явно.
- `services/recognition/src/genealogy_ocr/adapters.py` и `service.py`: штатный
  исполнитель проверяет закреплённый SHA-256 инвентаря **до** импорта модели и инференса.
  При несовпадении результат failed / `MODEL_VERSION_MISMATCH`, без текста и без
  технического fallback. Существующие пользовательские executors сохраняют свой API
  и проверку возвращённой версии. `rapid.py` проверяет наличие файлов до импорта RapidOCR.
- `.dockerignore`: ONNX исключены из контекста сборки. Веса монтируются отдельно read-only.
- Тесты: `apps/api/tests/test_health.py`, `test_app.py`, `test_auth.py`,
  `test_container_runtime.py`, корневой `tests/unit/test_ocr_providers.py`.
  Добавлен запрос `services/recognition/examples/rapidocr-page.request.json` для smoke.

Контракты, граф миграций, принятый каталог `ocr-02-cpu.json` и профиль
`print-cpu-pilot` не изменены. Статус completed означает успешное выполнение,
а не подтверждённую точность распознавания рукописей.

## Зависимости и локальные модели

Используется существующий extra `genealogy-ocr[rapidocr]`:
`rapidocr==3.10.0`, `onnxruntime==1.24.4` (CPU, без GPU runtime).
Основные зависимости recognition уже входят в Backend: Pydantic 2, Pillow 13,
PyYAML 6. pip также установит зависимости RapidOCR/ORT, включая NumPy, OpenCV,
Shapely, pyclipper, OmegaConf и их зависимости. Их разрешённые версии определяются
метаданными extra; полный транзитивный OCR-lock здесь не заявлен. Ограничения
`apps/api/requirements.lock` сохраняют версии общего API runtime; сборка выполняет
`pip check`. Фактические версии следует сохранить через `python -m pip freeze`
из проверенного образа. Системные библиотеки target: `libgl1`, `libglib2.0-0`,
`libgomp1`; Tesseract сохраняется. PyTorch/Paddle/CUDA для этого профиля не нужны.

Под каталогом `infra/ocr/weights` (или эквивалентным каталогом Central):

| Путь относительно weights | SHA-256 из существующей поставки |
| --- | --- |
| `rapidocr/det.onnx` | `090f04abcd9d9a7498bc4ebf677e4cb9bdce1fe4197ddb7e529f1ef44e1ff94f` |
| `rapidocr/rec.onnx` | `d804d23767efd82e188f591d77589d213d102a759785436c89ae6afb88721d05` |
| `tesseract/rus.traineddata` для возврата к Tesseract | `e16e5e036cce1d9ec2b00063cf8b54472625b9e14d893a169e2b0dedeb4df225` |

Каталог `services/recognition/profiles/ocr-02-cpu.json` закрепляет для RapidOCR
`sha256:e5c7bb8d2afe6c53c0b96c051007bfc22ed414c52f4fd36c72ed1036a17afbdb`:
это SHA-256 канонического JSON-инвентаря двух файлов, а не SHA одного ONNX.
Источники и лицензии весов указаны в `services/recognition/README.md`.
Файлы provision-ятся оператором заранее; приложение их не скачивает.
`engine_worker` блокирует Python socket-подключения, классификатор направления
отключён, CUDA/DML отключены. Требуются права чтения файлов и обхода каталогов
для UID 10001. Монтирование read-only также предотвращает замену весов во время работы.

## Проверка на Central перед переключением

Следующие команды — инструкция оператору; в рамках этой задачи они не выполнялись.
Команды сборки и smoke выполняются из корня репозитория, без запуска сервисов Compose.
Сборка требует заранее подготовленных пакетов либо доступа к системному/Python registry;
ONNX ни при сборке, ни при обработке не скачиваются.

```bash
docker build --target rapidocr -f examples/genealogy-service/apps/api/Dockerfile -t genealogy-api:rapidocr-cpu examples/genealogy-service
docker build -f examples/genealogy-service/apps/api/Dockerfile -t genealogy-api:tesseract examples/genealogy-service
```

Изолированная проверка импортов, UID 10001, чтения Python-файлов и Alembic heads
без БД и сети (pytest запускается в окружении с тестовыми зависимостями):

```bash
GENEALOGY_API_DOCKER_IMAGE=genealogy-api:tesseract GENEALOGY_RAPIDOCR_DOCKER_IMAGE=genealogy-api:rapidocr-cpu python -m pytest examples/genealogy-service/apps/api/tests/test_container_runtime.py -q
```

Для smoke подготовьте **новую отдельную** папку `/srv/genealogy-ocr-smoke`, доступную
для записи UID 10001. Существующие результаты не перезаписываются. Для повторного
прогона выберите другое имя после `/smoke/`. Пример ниже использует существующий
газетный JPEG 691 × 558, а не документы Production.

```bash
docker run --rm --network none --read-only --tmpfs /tmp:rw,nosuid,size=1g \
  --mount type=bind,source="${PWD}/examples/genealogy-service/infra/ocr/weights",target=/opt/ocr/weights,readonly \
  --mount type=bind,source="${PWD}/tests/ocr_benchmark/images",target=/input/tests/ocr_benchmark/images,readonly \
  --mount type=bind,source=/srv/genealogy-ocr-smoke,target=/smoke \
  genealogy-api:rapidocr-cpu python -m genealogy_ocr --normalized \
  --request /opt/genealogy-ocr/examples/rapidocr-page.request.json \
  --catalog /opt/genealogy-ocr/profiles/ocr-02-cpu.json \
  --weights-root /opt/ocr/weights --image-root /input --output /smoke/rapidocr-001
```

Проверьте exit 0, `result.json`, `ocr-result.json`, строки, bbox/polygon, версии,
SHA-256 весов и статус качества. Для качества нужен отдельный набор русских
исторических страниц и проверенные человеком транскрипции; сравните CER/WER и
чтение колонок/таблиц с Tesseract. Газетный smoke не доказывает качество скорописи.
Можно дополнительно запустить реальный CPU-тест без Tesseract:

```bash
GENEALOGY_OCR_CPU_WEIGHTS=/absolute/weights python -m pytest tests/unit/test_ocr_providers.py -q -k real_rapidocr_cpu_with_shipped_catalog
```

Этот тест требует локально установленного recognition extra. Отсутствующие или
повреждённые модели не заменяются скачиванием либо результатом другого провайдера.

## Подключение и возврат

Используйте текущие Central project name, volumes, env-file и пути. Имена и адреса
работающих сервисов по этой инструкции менять не нужно. Для включения overlay
к существующему `infra/compose.yaml` добавляется `infra/compose.rapidocr.yaml`.
В существующем Compose уже есть `./ocr:/opt/ocr:ro` для Worker.

Сначала можно только собрать Worker с overlay; это не изменит работающие контейнеры:

```bash
docker compose -f examples/genealogy-service/infra/compose.yaml -f examples/genealogy-service/infra/compose.rapidocr.yaml build worker
```

Настройки подготовленного Worker:

```dotenv
OCR_CATALOG_PATH=/opt/genealogy-ocr/profiles/ocr-02-cpu.json
OCR_WEIGHTS_ROOT=/opt/ocr/weights
OCR_PROFILE=rapidocr-cyrillic-cpu
```

`OCR_PROFILE` читается при старте процесса. После проверки качества оператор
применяет настройку в согласованное окно, завершив текущую задачу Worker, затем
пересоздаёт **только Worker** с тем же Compose project и `--no-deps`.
`PROCESSING_ENABLED`, handler, queue, DB и загрузки автоматически не меняются.
Для возврата достаточно `OCR_PROFILE=print-cpu-pilot` и того же контролируемого
перезапуска Worker; расширенный образ уже содержит Tesseract. Возврат не требует
пересборки, если сохранён `weights/tesseract/rus.traineddata`. Глобальный профиль
применяется к последующим запускам OCR, опубликованные результаты сохраняются.

Исправленный образ API и dispatcher интегрируется отдельно обычной процедурой
Central; эта работа не выполняет их пересоздание или миграции.

## Ресурсы: измерения и предварительные оценки

В этой среде нет Docker Engine, RapidOCR/ONNX Runtime и настоящих ONNX-моделей.
Поэтому CPU/RAM/размер Linux-образа/скорость инференса **не измерены**.
Мок-тесты не используются как оценка производительности. Ранее сохранённые отчёты
других прогонов также не считаются измерениями этой задачи.

| Ресурс | Измерено в этой задаче | Предварительный резерв для одного Worker |
| --- | --- | --- |
| CPU | Нет измерения инференса | 2–4 vCPU, начать с одной страницы одновременно |
| RAM | Нет измерения RSS/cgroup peak | 2–4 GiB для OCR Worker; 4–8 GiB на весь Central как начальная оценка, зависит от прочих сервисов |
| Диск образа | Сборки Linux не было | 2–4 GiB свободно на образ и слои, дополнительно место на build cache |
| Диск моделей | Файлы отсутствуют; известны только закреплённые хеши | Резерв 0.5 GiB на оба ONNX, Tesseract и лицензии; уточнить по фактическим файлам |
| Изображения/результаты/tmp | Тестовый вход 691 × 558 px | Отдельно по объёму документов; RGB-буфер 25 Мп ≈ 72 MiB, полное потребление выше из-за копий и тензоров |

Это планирование, не минимальные гарантии. На Central измерьте `docker image inspect`
(`Size`), `du` для весов и результатов, peak RSS/cgroup memory и время из
`attempts[].result.runtime.seconds` на нескольких размерах страниц. Существующие
тайм-ауты профиля/страницы/задачи сохранены; менять их следует по результатам замеров.

## Локальная проверка

- Backend (`test_app.py`, `test_health.py`, `test_auth.py`, `test_container_runtime.py`): **29 passed, 11 skipped**, 144.34 с. Пропущены проверки реальных PostgreSQL/Redis и двух Docker-образов.
- Повторный финальный прогон Health Check после уточнения временных фикстур графа: **11 passed**, 79.03 с.
- Ruff check: пройден; Ruff format --check: 300 файлов без изменений.
- `devbridge test --check stub-demo`: пройден; devbridge.yaml не изменялся.
- YAML overlay и новый PageRequest валидированы; `git diff --check` пройден. Compose CLI и сборка Docker здесь недоступны.
- Реальный RapidOCR inference не выполнялся: нет runtime и настоящих ONNX. Проверены CPU-параметры адаптера, RGB PNG-подготовка настоящего JPEG с подставленным ответом движка, кириллица/геометрия/confidence в OCR-контракте, отказ до инференса при отсутствии/изменении каждого ONNX, запрет сетевых скачиваний в worker. Для реального smoke добавлен отдельный opt-in тест с закреплённым каталогом.
- Полный корневой pytest (`-n 4 --dist=worksteal`): **340 passed, 4 skipped, 1 failed**, 1060.38 с. Единственный сбой — существующий `test_import_does_not_import_engines_or_download`: его дочерний Python не уложился в 20 секунд под параллельной нагрузкой. Отдельный повтор без параллельной нагрузки: **1 passed**, 5.23 с. Итого все 341 непропущенный тест прошли хотя бы один раз; единый полный прогон содержит один timeout, поэтому полностью зелёным он не объявляется. Пропуски: два реальных Tesseract/Iskra-сценария и два реальных CPU OCR-сценария без локальных весов. Предыдущий общий прогон с двумя процессами остановлен по внешнему лимиту 900 с без зарегистрированных ошибок тестов.

Первоначальные sandbox-прогоны остановлены после зависания; итоговые pytest запущены вне Windows sandbox для работы внутренних asyncio/TestClient loopback-сокетов. Из окружения удалены `GENEALOGY_TEST_*`: реальные серверы не использовались. SQLite-тесты создавали только временные базы; миграции серверной БД не запускались. Имеется предупреждение установленного Starlette о deprecated связке TestClient/httpx; к изменению readiness оно не относится.
