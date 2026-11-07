> B-01+B-02: runtime вынесен в устанавливаемый `genealogy-ocr`.
> Сначала из корня установите `python -m pip install ./examples/genealogy-service/services/recognition`.
> Старые импорты adapters/recognition_interface сохранены как compatibility facade.
> Исторические описания ниже относятся к исходному эксперименту; текущий runtime не импортирует DevBridge или tests.

# Единый воспроизводимый OCR/HTR benchmark

Сценарий объединяет существующие `image_preparation.prepare`, `ocr_adapters.run_ocr`, `ocr_evaluation.compare/aggregate/export_report`. Используются те же Pydantic-модели Sample/Result v1.0 и JiWER; новых OCR-алгоритмов, схем production или очередей нет. Набор и результаты изолированы от управляемого примера генеалогического сервиса.

## Одна команда полного smoke

Из корня checkout, после установки лёгких зависимостей:

```text
python -m experiments.ocr_benchmark --mode smoke --config experiments/ocr_benchmark/smoke.json
```

Команда читает manifest, проверяет SHA-256 и записи проверки, сохраняет исходные данные, создаёт оригинал и вариант контраста, выполняет **синтетический stub**, сравнивает его заранее заданный ответ с синтетическим approved-эталоном и экспортирует JSON/CSV/Markdown. Вход — маленький PNG с ASCII-надписью TEST, созданный Pillow; ответ TAST задан отдельно в predictions.json. Это проверка одной известной подстановки, **не результат настоящего OCR и не исторический документ**. Эталон никогда не используется как ответ stub.

`run_id` генерируется автоматически. Вывод: `.verification/ocr-benchmark/run-DATE-UUID/`. Для собственного ID добавить `--run-id my-run-001`. Существующий каталог всегда отклоняется; перезаписи/удаления/resume нет. Для повторения выбрать новый ID. Опция `--root PATH` задаёт корень относительных путей **в конфигурации**; путь аргумента `--config` разрешается относительно текущего рабочего каталога.

## Чистый checkout

Нужен Python 3.12+ и системные возможности для Pillow/OpenCV. Создать и активировать отдельное venv:

```text
python -m venv .venv
```

Windows PowerShell: `.venv/Scripts/Activate.ps1`; Linux/macOS: `source .venv/bin/activate`. Затем:

```text
python -m pip install -e ".[dev]"
python -m pip install -r experiments/ocr_benchmark/requirements.txt
python -m experiments.ocr_benchmark --mode smoke --config experiments/ocr_benchmark/smoke.json
python -m pytest tests/unit/test_benchmark_runner.py
```

requirements переиспользует файлы зависимостей подготовки и JiWER. Torch, Paddle, Transformers, EasyOCR и веса в него не входят. Установка пакетов — отдельный шаг с доступом к package index или заранее подготовленному wheelhouse; сам smoke не обращается к сети и не вызывает модели. В существующий CI на Windows/Linux добавлены установка этих лёгких зависимостей и та же smoke-команда; 16 тестов сценария входят в обычный pytest. Workflow не запускает реальный inference и не публикует отчёты наружу.

Для offline-машины подготовить подходящие wheels на разрешённой машине и установить их через стандартный pip `--no-index --find-links`. Зафиксировать использованные версии после первого запуска. Диапазоны requirements не являются lock-файлом. Совпадение версий, входных хешей и параметров обеспечивает воспроизводимость сценария; побайтовое совпадение времени/ID и результатов недетерминированных GPU kernels не обещается.

## Manifest и реальные данные

Manifest — **явный список ссылок на Sample v1.0**, без второго формата эталонов:

```json
{
  "schema_version": "1.0",
  "samples": [
    "samples/newspaper/newspaper-001.json",
    "samples/metric_book/metric-001.json"
  ]
}
```

Пути здесь относительно dataset_root. Каждый файл должен лежать в `samples/DOCUMENT_TYPE/IMAGE_ID.json`; типы newspaper/metric_book/revision_list берутся из уже существующего контракта. PNG/JPEG/TIFF и их SHA-256, размеры, source, язык, script, транскрипции и review задаются в Sample. Зарегистрировать их по [README набора](../../tests/ocr_benchmark/README.md). Источники не изменяются. Папка `samples/` зарезервирована для метаданных и не может содержать исходное изображение. Один sample — один растровый кадр; многостраничный TIFF сначала разделить существующей подготовкой.

Старый `tests/ocr_benchmark/manifest.json` — массив с сокращёнными записями — **не совместим с этим manifest**. Его слова approved недостаточно: нужны валидные Sample, хеши и review.content_sha256. Сценарий не мигрирует и не одобряет такие записи автоматически. Не помещать этот runner manifest рядом с legacy под тем же именем: создать, например, `runner-manifest.json`.

Сейчас самодостаточный демонстрационный manifest находится в fixtures/. Поддержка метрических книг и ревизий предусмотрена форматом; доступные реальные рукописные данные и результаты для них здесь не имитируются. Для реальных газет сначала создать регистрации; наличие JPEG/references/*.txt не делает их утверждённой контрольной выборкой.

## Декларативный план

См. полный [smoke.json](smoke.json). Валидация — существующая Pydantic-библиотека проекта, `extra=forbid`; shell hooks/произвольных команд в плане нет.

| Поле | Значение |
|---|---|
| dataset_root | Каталог canonical Samples и изображений относительно --root |
| manifest | Путь manifest относительно dataset_root |
| output_root | Изолированный каталог новых запусков относительно --root |
| weights_root | Корень вручную подготовленных локальных весов |
| preparation | Существующий Config: независимые variants, max_pixels, max_input_bytes |
| models | Уникальный name и существующий EngineConfig в adapter; expected_model_version для pin |
| target | page либо regions (все вручную размеченные области выбранных Samples) |
| evaluation | Существующий EvaluationConfig: page/regions track, synthetic opt-in, мягкие правила |
| limits | max_samples, max_jobs, wall_budget_seconds, concurrency=1 |
| smoke_predictions | Необязательный файл фиксированных **только синтетических** ответов; путь относительно --root |
| input_run | Каталог завершённого запуска для evaluate; путь относительно --root |

Параметры моделей включают engine, weights, device, timeout_seconds, а для VLM также max_pixels/max_new_tokens и input_scope. GPU используется только при явном device=cuda:N и наличии поддержки. Alias позволяет сравнить несколько конфигураций одного движка. `expected_model_version` — `sha256:` + digest существующего `weight_inventory`; фактические хеши весов и processor уже сохраняет адаптер. `null` означает незакреплённые веса: наблюдавшаяся версия всё равно записывается, но для контрольных сравнений рекомендуется pin. При несовпадении сохраняется исходное предсказание в rejected_predictions/, а сравнение получает failed/MODEL_VERSION_MISMATCH.

В smoke модели из списка **не выполняются и не получают вымышленные результаты**: единственный engine — synthetic-stub. Предсказания могут быть заданы только для synthetic Samples. На реальном образце smoke проверит подготовку, но распознавание останется SMOKE_NO_INFERENCE, а качество NOT_EVALUATED. Без файла предсказаний smoke вообще не подставляет текст. Для количественного отчёта по синтетике требуется явное include_synthetic=true, как в демонстрационном плане.

## Inference и evaluate

Подготовить отдельный план с реальным dataset_root/manifest и выбранными моделями. Установку runtime и получение весов выполнять отдельно по [OCR adapter guide](../ocr_adapters/README.md) и [HTR/VLM guide](../ocr_adapters/HTR_VLM.md), с согласованными ресурсами. Запуск:

```text
python -m experiments.ocr_benchmark --mode inference --config LOCAL_PLAN.json --run-id inference-001
```

Этот режим выполняет **подготовку → распознавание → оценку** одной командой. Если approved-эталонов нет, распознавание сохраняется, качество NOT_EVALUATED. Движки запускаются последовательно; загрузка модели включена в их runtime. Ошибки отдельных вариантов/движков не обнуляют метрики и не отменяют успешные задания.

Пересчитать качество сохранённого запуска, например после ручного утверждения эталонов:

```text
python -m experiments.ocr_benchmark --mode evaluate --config LOCAL_PLAN.json --input-run .verification/ocr-benchmark/inference-001 --run-id evaluation-001
```

Evaluate не вызывает подготовку или модели и не читает веса. Он использует **текущие** валидные эталоны из manifest и сохранённые raw results, производные изображения и metadata предыдущего запуска. Выбор исходных image IDs/хешей, модели и параметры подготовки должны совпасть. Менять статусы/текст эталонов с новой ручной проверкой и правила мягкой нормализации можно. Изменение границ/порядка ROI отмечается ошибкой сравнения; строки не сопоставляются по сходству. Исходный запуск должен оставаться доступным: новый evaluate хранит ссылку и SHA его run.json, а также свой snapshot эталонов.

Для демонстрации evaluate без моделей использовать тот же smoke.json и путь к завершённому smoke-запуску. Маркер SMOKE_FIXTURE_ONLY сохраняется и после повторной оценки.

## Происхождение изображения и сравнение

`inputs/` содержит побайтовые копии выбранных исходных изображений и Sample JSON; approved-записи не изменяются. Для каждого подготовленного входа создаётся отдельный derived Sample с missing_reference и своим image ID/hash. В `results/` лежит **оригинальный canonical Result модели для этого производного входа**.

Оценщик получает отдельное `comparison/` представление с явной связью исходного и производного ID/hash и preparation metadata. Для целой страницы текст сравнивается с исходным эталоном; native boxes сохраняются только без геометрического изменения. После поворота/масштабирования они не выдаются за исходные: region track получит ограничение/NOT_EVALUATED. Поворот с возможным обрезанием помечается ROTATION_MAY_CLIP_CONTENT.

При target=regions каждый crop сравнивается с **соответствующей** ручной областью, её bbox и reading_order. Это координаты цели распознавания, не найденные моделью boxes; raw engine geometry остаётся в оригинальном Result. Один неудачный crop не мешает сравнению остальных областей. Для TrOCR оператор обязан выделять именно одну строку на ROI и задать input_scope=line; автоматического определения строк здесь нет. При target=regions обязателен evaluation.track=regions. Для page можно выбрать regions track при наличии совместимой native geometry; автоматического IoU/text matching нет.

## Результаты

```text
RUN/
  run.json                       # ID, конфиг/hash, код/env, входы, индекс, время, ошибки
  inputs/                        # неизменённые исходные изображения и Sample JSON
  prepared/manifest.json         # варианты, SHA, параметры и отображения координат
  prepared/...                   # производные растры и metadata
  derived/...                    # canonical Samples для производных входов, без новых approvals
  results/...                    # canonical raw Result каждого задания
  rejected_predictions/...       # оригинальный ответ при нарушенном pin (если был)
  comparison/...                 # явные входы сравнения с исходными эталонами
  evaluation/report.json         # модели/страницы/единицы, дипломатические и soft counts
  evaluation/units.csv
  evaluation/aggregates.csv
  evaluation/executions.csv
  summary.json, summary.csv, summary.md
  executions.csv                 # исходные статусы, длительность, ошибки и ресурсы при наличии
```

`run.json.status` — success/partial/failed, отдельно от evaluation EVALUATED/NOT_EVALUATED. Успешная подготовка не означает измеренную точность. CSV содержит run_id, модель/версию, вариант, cohort, script и документный тип; Markdown — компактную дипломатическую сводку. CER/WER — доли, не проценты; больше 1 возможно при вставках. Пустое значение/тире означает отсутствие метрики, а не ноль.

Панели printed и handwritten разделены; mixed и unknown сохранены отдельно. Все три типа документов показаны, включая отсутствующие с NOT_EVALUATED. Синтетика отделена от реальных данных. Одноимённый model alias с разными фактическими версиями/устройствами не объединяется в одну оценку. Агрегаты считаются существующей функцией по суммам S/D/I и длинам, отдельно по вариантам и областям/страницам. Только approved участвуют; reviewed/draft/missing_reference исключены. Правила soft остаются теми же и не заменяют дореформенные буквы.

В окружении сохраняются Python, ОС, Git SHA/dirty, SHA исходного кода компонентов и DevBridge, версии установленных пакетов; ядро не вызывает сеть. При отсутствии Git SHA=null и хеши кода остаются. Ресурсы адаптера переносятся при наличии измерений; RAM/VRAM не измеряются и не ограничиваются этим runner, null не заменяется оценкой. Ограничения пикселей/байт и числа заданий проверяются, concurrency=1. Wall budget проверяется перед заданиями и уменьшает worker timeout до оставшегося времени; это **не жёсткий OS deadline** для подготовки, хеширования или экспорта. Для модели действуют штатные ограничения входных пикселей/токенов.

Новый запуск не перезаписывает предыдущий. При ошибке после резервирования каталога сохраняется failed run.json и уже записанные артефакты; такой каталог не возобновляется. Ошибки конфигурации/manifest до резервирования завершают CLI кодом 2; завершённый partial — кодом 1; success — 0. Отсутствие approved-эталонов само по себе не ошибка исполнения. Реальные модели в рамках реализации этого сценария **не запускались**, метрик качества исторических документов нет.
