# B-01 + B-02 — Самостоятельный OCR-компонент и реальные проверки

Дата: 7 ноября 2026. Рабочая ветка `integration/A-B`, исходный HEAD
`4bcec5ee3a4328be9a8c41a8a4bc7d388a092f25`. Перед изменениями проверены чистое дерево и
наличие в истории Backend `82dfeca` и всех разработок B через `59c24da`.
Merge/rebase/commit/push/fetch не выполнялись. DevBridge core, FastAPI, PostgreSQL,
production и принятые общие контракты не изменены. Созданы контекст и snapshot задачи B-01-B-02.
Полного оригинала ТЗ в доступной проектной документации нет: использованы требования пользователя,
docs/requirements.md и имеющиеся архитектурные документы/отчёты B и A-01.1–A-01.4.

## 1. Реализованные изменения

Создан пакет `genealogy-ocr==0.1.0` в `examples/genealogy-service/services/recognition`.
Перенесены существующие адаптеры, модели результата/источника, обработчик Python-движков,
сервис выбора модели и локальное хранение исходных результатов/исправлений.
Production runtime не импортирует `devbridge`, `tests` или `experiments`.
Старые экспериментальные импорты сохранены через compatibility facade; benchmark использует
те же классы Result/Sample, отдельного несовместимого формата не создано.
Существующие тесты и утверждения не удалены. Новый test_ocr_package.py проверяет границу пакета.

Добавлены PageRequest/PageOutcome и DocumentRequest/DocumentOutcome v1.0, OCRService и CLI.
Для SDK-вызова не требуются файл benchmark Sample, эталон или фиктивная транскрипция.
Исходные RecognitionRequest/RecognitionOutcome 0.1-experimental и Result v1.0 сохранены.
SDK сохраняет фактический запрос страницы; ссылки на несуществующий Sample-файл не возвращаются.

Диапазон Pillow приведён к `>=13,<14`, включая прежний файл generative requirements.
Базовая совместная установка с Backend и чистая установка проверены на Pillow 13.
Совместимость реального Transformers/Paddle/EasyOCR runtime с этим набором пока не проверена;
для тяжёлых runtime предусмотрены отдельные extras и изолированные окружения.
Обновлены команды установки в README/CI. Trusted devbridge.yaml не менялся.

## 2. Архитектура готового OCR-модуля

- `data.py`: единственные общие модели изображения, provenance и Result, SHA-256 и валидация.
- `adapters.py`: run_ocr/EngineConfig, локальные веса, вызов движка, исходный текст,
  нативные observations/regions, версия/хеши, параметры, время и явные ошибки.
- `engine_worker.py`, `generative.py`: отдельный процесс Python API, ленивые imports,
  offline/local-weights параметры, GPU только при явном выборе.
- `service.py`, `contracts.py`: явный alias модели, один opt-in резерв при техническом сбое,
  обе попытки и их результаты, model pin, неизменяемые исходные ответы.
- `api.py`: вызов страницы/документа без инфраструктуры benchmark, проверка принадлежности
  страниц document_id, уникальности page/processing IDs и номеров, агрегирование состояний.
- `storage.py`, `local.py`: валидированные относительные пути, атомарные JSON-записи,
  отдельные результаты и исправления, отказ повторной записи того же результата.
- `cli.py`: вызов установленного пакета вне checkout; нет зависимости от cwd репозитория
  при передаче абсолютных входных путей. Console script: `genealogy-ocr`.

Обязательные зависимости — Pydantic 2, Pillow 13, PyYAML 6. Ни один тяжёлый движок/веса
не устанавливается при базовой установке. Benchmark, JiWER, OpenCV и проверка эталонов остаются
отдельными исследовательскими инструментами. stub.py не входит в distribution.

Успех/partial/failed разделены. Документ completed только при completed всех страниц;
failed при failed всех, иначе partial. Пустой successful OCR не объявляется доказательством
качества. quality_status остаётся NOT_ASSESSED. Отсутствующие координаты/confidence не выдумываются.

## 3. Команды установки и запуска

Из корня репозитория, PowerShell, Python 3.12+:

```powershell
python -m venv .verification/ocr-env
.\.verification\ocr-env\Scripts\python.exe -m pip install -r examples/genealogy-service/services/recognition/runtime-verified.lock
.\.verification\ocr-env\Scripts\python.exe -m pip install --no-deps ./examples/genealogy-service/services/recognition
.\.verification\ocr-env\Scripts\python.exe -m genealogy_ocr --help
```

runtime-verified.lock фиксирует проверенный базовый Windows-набор, без нейросетевых runtime/весов.
Для выбранного семейства отдельно доступны `[paddle]`, `[easyocr]`, `[generative]`;
подходящий CPU/CUDA framework выбирается оператором. Все три extras вместе не требуются.

Типизированные вызовы и пример DocumentRequest: [руководство SDK](examples/genealogy-service/services/recognition/README.md).
Вызов существующей страницы с настоящим Tesseract после подготовки локального runtime:

```powershell
.\.verification\ocr-env\Scripts\python.exe -m genealogy_ocr --request docs/ocr/b02/requests/newspaper_01.json --catalog docs/ocr/b02/real-catalog.json --image-root . --weights-root .verification/b02-tesseract/weights --output .verification/NEW_REAL_OCR_RUN
```

Для остальных четырёх изображений заменить имя request; output должен быть новым.
Для DocumentRequest добавить `--document`. Коды выхода: 0 — completed, 2 — partial/failed OCR,
1 — ошибка входа/конфигурации/записи. Это статус исполнения, не оценка достоверности текста.

Локальная подготовка Tesseract в этой сессии: архив инсталлятора распакован имеющимся 7-Zip,
выбраны tesseract.exe и DLL, инсталлятор НЕ запускался. Веса помещены в
`.verification/b02-tesseract/weights/tesseract/rus.traineddata`. Системная установка,
постоянный PATH и production не менялись. Пользователь может указать другой доверенный
локальный executable в серверном каталоге. Автоскачивания из SDK нет.

Источники и проверенные скачанные файлы:

- Runtime: [Windows-сборка из источника, указанного UB Mannheim](https://github.com/UB-Mannheim/tesseract/wiki),
  [release 5.5.3](https://github.com/tesseract-ocr/tesseract/releases/download/5.5.3/tesseract-ocr-w64-setup-5.5.3.20260724.exe),
  26 573 224 байта, SHA-256 `bee9e3434bd94fd65387d9be28cd467a41f61b1275383b55b0f59a1331270ae4`.
- Русские веса: [tessdata_fast, tag 4.1.0](https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/4.1.0/rus.traineddata),
  3 861 738 байт, SHA-256 `e16e5e036cce1d9ec2b00063cf8b54472625b9e14d893a169e2b0dedeb4df225`.

Крупные веса Paddle/EasyOCR/TrOCR/Qwen не скачивались. Бинарники и traineddata находятся только
в ignored .verification, не входят в Git-изменения/пакет. Windows Authenticode показал подпись
Universität Mannheim со статусом UnknownError; полная проверка цепочки доверия не подтверждена.
Воспроизводимые конфиги, URL, размеры и хеши записаны в docs/ocr/b02; исходные файлы не публиковались
во внешних OCR-сервисах.

## 4. Поддерживаемые модели

| Движок | Поддержка runtime | Фактическая проверка |
|---|---|---|
| Tesseract rus | CLI, CPU, TXT/TSV, явный psm | Реальный 5.5.3.20260724 + tessdata_fast 4.1.0, пять газетных JPEG |
| PaddleOCR | v5 mobile detector + Cyrillic mobile recognizer, локальные веса | Обвязка/mock-тесты; настоящий runtime/веса отсутствуют |
| EasyOCR | CRAFT/cyrillic_g2, ru, download_enabled=False | Обвязка/mock-тесты; настоящий runtime/веса отсутствуют |
| TrOCR RU | Экспериментальный raxtemur/trocr-base-ru; одна выделенная строка | Нет runtime/весов и зарегистрированных реальных строк; inference не выполнялся |
| Qwen3-VL-2B | Экспериментальный локальный safetensors, строгая транскрипция | Нет runtime/весов; inference не выполнялся |

Наличие адаптера не подтверждает качество исторической рукописи. Kraken/CRNN/Iskra orus,
описанные в прежних исследованиях, не являются реализованными backend этого пакета.

## 5. Результаты реальных OCR-проверок

Через wheel в чистом venv, без DevBridge/tests/experiments, действительно вызван Tesseract
на пяти существующих газетных фрагментах. synthetic=false. Каждый запуск сохранил текст,
нативные regions, контрольные суммы, параметры, время и исходный Result.
Это небольшие фрагменты, а не оценка производительности полноразмерных архивных страниц.
Тип newspaper взят из прежнего manifest; архивная датировка независимо не подтверждалась.

| Изображение | Размер | Состояние SDK | Символов | Regions | Время, с |
|---|---|---|---:|---:|---:|
| newspaper_01 | 691×558 | completed | 276 | 32 | 1.139 |
| newspaper_02 | 700×684 | completed | 233 | 26 | 0.938 |
| newspaper_03 | 691×462 | completed | 328 | 42 | 1.228 |
| newspaper_04 | 581×435 | completed | 260 | 33 | 0.906 |
| newspaper_05 | 554×483 | completed | 310 | 35 | 1.262 |

Дополнительно успешно повторён CLI-вызов для newspaper_01 по опубликованному real-catalog.json:
[исходный результат CLI](docs/ocr/b02/real/cli-repeat-newspaper_01.json). Итого 6 реальных
вызовов на 5 разных изображениях; повтор не увеличивает объём независимой выборки.

Общее время пяти первичных Result около 5,47 с. Оно включает проверку входа/весов, временный RGB PNG,
вызов CLI и загрузку модели; RAM/VRAM не измерялись. Это единичный локальный опыт без статистического
сравнения скорости. psm=3, oem=1, lang=rus, CPU, timeout=120 с, без fallback.
Model pin: `sha256:9915cb86757c4dba988d6d5017b1fcd2c7b38e17e3c0e3766432f4025ee50199`.

Исходные JPEG проверены до/после — SHA-256 совпадает. Реальные результаты:
[docs/ocr/b02/real](docs/ocr/b02/real), сводка [real-execution.json](docs/ocr/b02/real-execution.json).
Сохранены исходные bytes JSON без редактирования метаданных, чтобы не нарушить result_sha256;
в них остаются реальные абсолютные пути локального executable. Переносимый каталог запуска
хранится отдельно в real-catalog.json. Локальные source/document/page IDs этих опытов не выдаются
за уже созданные записи PostgreSQL.

| Тип материала | Реальные изображения | Реальные вызовы | Состояние проверки |
|---|---:|---:|---|
| Газеты | 5 | 6 Tesseract, включая один CLI-повтор | Исполнение проверено; качество ещё не оценено |
| Метрические книги | 0 | 0 | Только synthetic sample, реальный HTR не проверен |
| Ревизские сказки | 0 | 0 | Только synthetic sample, реальный HTR не проверен |

Изначальные проверки отсутствующих моделей сохранены в evidence.json с фазой до локальной
подготовки Tesseract. Они не считаются inference; для TrOCR проверена только недоступность
предпосылок, полная газетная страница за строку не выдавалась.

Предварительные профили в profiles/document-policy.json: newspaper — технически проверенный
контроль Tesseract rus, необязательный явный Paddle-резерв; metric_book/revision_list — DEFERRED,
без выбранного по умолчанию победителя. Автоматический выбор по качеству отключён.

## 6. CER/WER и оценка качества

Официальная оценка на реальных документах: **NOT_EVALUATED**, CER/WER не вычислены.
В каноническом датасете 3 synthetic Samples, 0 real Samples и 0 проверенных real approved-единиц.
Пять legacy-транскрипций/approved-меток существуют, но не содержат канонических свидетельств
review и привязки к контрольным суммам. Они не были автоматически переутверждены.

Прежний оценщик запущен с include_synthetic=false; результат models=[], units=[], input_errors=[].
[quality-not-evaluated.json](docs/ocr/b02/quality-not-evaluated.json) фиксирует отсутствие допустимых
единиц, а не нулевую ошибку OCR. Сравнить движки по качеству нельзя: реальный запуск выполнен
только для Tesseract, утверждённые реальные эталоны отсутствуют.

Дореформенные ѣ/і/ѳ/ѵ/ъ в программе не заменяются современными буквами. Это не гарантия,
что конкретная модель прочитает их правильно. Качество на рукописях, таблицах, именах,
сокращениях, нескольких колонках и новых фондах остаётся непроверенным.

## 7. Непроверенные сценарии и ограничения

- Реальные PaddleOCR/EasyOCR/TrOCR/Qwen, GPU, полноразмерные сканы и рукописные материалы.
- Качество OCR, пригодность дореформенного алфавита конкретных моделей, CER/WER и рейтинг движков.
- Полная интеграция с API/Worker/outbox, владение документами, artifact publication/fencing,
  идемпотентность повторного job, отмена всего дерева inference-процессов и авторизация.
- Docker/Linux/настоящий Redis: в Backend-регрессии использован явно обозначенный TCP-эмулятор
  Redis и реальная PostgreSQL 18.6. PostgreSQL 17.6 в Compose не проверялась.
- WSL-обход ограничен 15 секундами и завершился timeout; WSL/дистрибутивы не сбрасывались.
- LocalRecognitionStore защищает исходные результаты через интерфейс, не через файловые ACL;
  неудачная запись может оставить зарезервированный каталог для явного разбора.
- Текущие адаптеры требуют RGB/L/1 и single-frame raster. RGBA/CMYK/palette/нестандартный TIFF
  нуждаются в явном производном изображении с provenance. Для TrOCR нет собственной сегментации строк.
- Синхронный вызов SDK нельзя выполнять в event loop FastAPI/heartbeat Worker.
- Документ без эталона может успешно распознаться, но качество остаётся NOT_ASSESSED.

Собственные модели, обучение, извлечение персон, родство, алгоритмы C, авторизация и новая
система хранения оригиналов не реализовывались.

## 8. Перечень изменённых файлов

- `.github/workflows/ci.yml`
- `B-01-B-02-report.md`
- `README.md`
- `docs/ocr/b02/evidence.json`
- `docs/ocr/b02/quality-not-evaluated.json`
- `docs/ocr/b02/real-catalog.json`
- `docs/ocr/b02/real-execution.json`
- `docs/ocr/b02/real/cli-repeat-newspaper_01.json`
- `docs/ocr/b02/real/newspaper_01.json`
- `docs/ocr/b02/real/newspaper_02.json`
- `docs/ocr/b02/real/newspaper_03.json`
- `docs/ocr/b02/real/newspaper_04.json`
- `docs/ocr/b02/real/newspaper_05.json`
- `docs/ocr/b02/requests/newspaper_01.json`
- `docs/ocr/b02/requests/newspaper_02.json`
- `docs/ocr/b02/requests/newspaper_03.json`
- `docs/ocr/b02/requests/newspaper_04.json`
- `docs/ocr/b02/requests/newspaper_05.json`
- `docs/ocr/b02/verification.json`
- `examples/genealogy-service/services/recognition/README.md`
- `examples/genealogy-service/services/recognition/examples/page.request.json`
- `examples/genealogy-service/services/recognition/profiles/document-policy.json`
- `examples/genealogy-service/services/recognition/profiles/pilot_catalog.json`
- `examples/genealogy-service/services/recognition/pyproject.toml`
- `examples/genealogy-service/services/recognition/runtime-verified.lock`
- `examples/genealogy-service/services/recognition/src/genealogy_ocr/__init__.py`
- `examples/genealogy-service/services/recognition/src/genealogy_ocr/__main__.py`
- `examples/genealogy-service/services/recognition/src/genealogy_ocr/adapters.py`
- `examples/genealogy-service/services/recognition/src/genealogy_ocr/api.py`
- `examples/genealogy-service/services/recognition/src/genealogy_ocr/cli.py`
- `examples/genealogy-service/services/recognition/src/genealogy_ocr/contracts.py`
- `examples/genealogy-service/services/recognition/src/genealogy_ocr/data.py`
- `examples/genealogy-service/services/recognition/src/genealogy_ocr/engine_worker.py`
- `examples/genealogy-service/services/recognition/src/genealogy_ocr/generative.py`
- `examples/genealogy-service/services/recognition/src/genealogy_ocr/local.py`
- `examples/genealogy-service/services/recognition/src/genealogy_ocr/service.py`
- `examples/genealogy-service/services/recognition/src/genealogy_ocr/storage.py`
- `examples/genealogy-service/tasks/B-01-B-02.json`
- `experiments/ocr_adapters/README.md`
- `experiments/ocr_adapters/adapters.py`
- `experiments/ocr_adapters/generative.py`
- `experiments/ocr_adapters/requirements-generative.txt`
- `experiments/ocr_adapters/worker.py`
- `experiments/ocr_benchmark/README.md`
- `experiments/recognition_interface/README.md`
- `experiments/recognition_interface/contracts.py`
- `experiments/recognition_interface/service.py`
- `experiments/recognition_interface/storage.py`
- `tests/ocr_benchmark/README.md`
- `tests/ocr_benchmark/benchmark.py`
- `tests/unit/test_ocr_package.py`

Список включает Git-изменения. Локальные venv, wheel/build/egg-info, бинарники, веса, PostgreSQL
и .devbridge не входят в поставку. Изменения вне управляемого примера — перенос/compatibility
существующей B-системы, инструкции, CI, тесты и отчёт; core и trusted-конфигурация не менялись.
Все 14 доступных локальных/saved remote refs уже входят в историю integration HEAD.
Fetch и самостоятельного объединения веток не было.

## 9. Результаты автоматических тестов

| Проверка | Результат |
|---|---|
| OCR adapters/interface/benchmark + новые пакетные проверки | 99 passed |
| Повтор API/interface после окончательной формы PageOutcome | 35 passed |
| Полный финальный pytest репозитория, 2 worker | **304 passed**, 719,45 с |
| Backend A-01.1–A-01.4, реальная временная PostgreSQL | **157 passed, 9 skipped**, 223,25 с |
| Отдельный повтор старого теста миграции DevBridge | 1 passed |
| Benchmark smoke original/contrast | success, synthetic fixture; модель не выполнялась |
| Проверка канонического датасета | 3 Samples, 3 fixture Results, eligible_real={} |
| Wheel, чистый venv, импорт/CLI вне checkout | passed; DevBridge/tests/experiments/тяжёлых движков нет |
| Python engine subprocess вне checkout | Явная ModuleNotFoundError для отсутствующего EasyOCR; процесса модели нет |
| Совместная установка Backend + OCR | pip check passed, оба импорта, Pillow 13.0.0 |
| Ruff check / format, git diff --check | passed |

Первый полный параллельный прогон (4 worker): 303 passed, 1 failed. Старый тест
`test_migration_preserves_legacy_baseline_tasks_receipts_and_checks` получил WinError 5 при
os.replace временного manifest.json. Источник блокировки Windows не установлен. Core не менялся,
тест не отключался; отдельный повтор и весь повтор с двумя worker прошли.

9 пропусков Backend — варианты SQLite проверок, требующих PostgreSQL/отдельных процессов,
и прежний Windows symlink-тест без привилегии. PostgreSQL-варианты выполнены. Создана новая БД
`genealogy_b02_2801f43f_test` частного .verification/pg-a012 на порту 63554; схемы тестов убраны,
кластер после проверок остановлен, отсутствие postmaster.pid проверено. Production не затрагивалась.
Остаётся прежнее предупреждение Starlette о будущем переходе TestClient с httpx на httpx2.

Команды из корня:

```powershell
python -m pip install ./examples/genealogy-service/services/recognition
python -m pip install -r experiments/ocr_benchmark/requirements.txt
python -m pytest -n 2 --dist=loadscope --basetemp=.verification/NEW_TEST_DIRECTORY -q
python -m experiments.ocr_benchmark --mode smoke --config experiments/ocr_benchmark/smoke.json --run-id NEW_SMOKE_ID
python -m ruff check .
python -m ruff format --check .
```

Backend проверялся отдельным .verification/backend-venv с GENEALOGY_TEST_POSTGRES_URL на
одноразовую loopback БД и GENEALOGY_TEST_REDIS_EMULATOR=1. Для настоящего Redis существует
отдельная opt-in настройка тестов; эмулятор не выдаётся за Redis server.
Машиночитаемые результаты: [verification.json](docs/ocr/b02/verification.json).

## 10. Рекомендации по интеграции с Backend

1. Использовать установленный OCRService/PageRequest, получать оригинал через OriginalImageService
   и проверять принадлежность source/document/page в Backend, сохраняя его постоянные IDs.
2. Связать job attempt с отдельными page processing IDs и внутренними модельными attempts;
   общие IDs допускают больше символов, чем image/processing alias SDK — отображение явное.
3. Подготовить отдельную запись JSON-артефактов через существующие stored_files/artifact_versions,
   проверку execution token и идемпотентную публикацию. Оригиналы оставить read-only;
   текущий FileStorage оригиналов проверяет изображения и не принимает OCR JSON.
4. Вызывать SDK в управляемом процессе, согласовать отмену, deadline всех страниц/fallback,
   heartbeat и повторные попытки. SDK не заменяет PostgreSQL lifecycle и transactional outbox.
5. Преобразовывать partial/failed и диагностические сообщения в безопасные состояния/ошибки API;
   completed recognition не означает completed genealogy или доказанную достоверность сведений.
6. Сохранять первоначальные результаты и отдельные TextCorrection/parent versions с точным digest,
   не подставлять OCR confidence вместо уверенности в персоне или факте.
7. До выбора основного исторического профиля утвердить реальные эталоны, выполнить CER/WER по
   трём типам источников и испытать дополнительные модели. Не включать общий pipeline автоматически.

В рамках этой задачи полная интеграция A-01.5 не выполнялась. Общие contracts/lock не менялись.
