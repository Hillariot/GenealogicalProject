# OCR-06 — распознавание ревизских сказок

Добавлен опциональный CPU-профиль `revision-list-cpu`. До этой задачи тип `revision_list` уже принимался общим OCR/API, но профиль исторического почерка из OCR-05 его отклонял. Теперь этот профиль использует существующие RapidOCR PP-OCRv6 small и CRNN-CTC Russian через Polyscriptor. Многостраничная обработка, постоянные идентификаторы, SHA-256 исходников и контракт OCR-01 переиспользованы. [Модель рукописного текста](https://huggingface.co/achimrabus/crnn-ctc-russian) · [Polyscriptor](https://github.com/achimrabus/polyscriptor)

## Структура и ручная проверка

- Страницы идут по номеру исходного листа/скана. На листе сохраняются отдельные строки, нативный порядок детектора, прямоугольники в пикселях оригинала и оценки CTC. Нативные полигоны доступны в каноническом результате. Соседние детекции разделены переводами строки. Если одна рамка пересекает столбцы, строка внутри неё может содержать текст из нескольких столбцов.
- Строка с низкой оценкой и обнаруженная область без текста отмечаются для ручной сверки. Порядок детектора может отличаться от порядка чтения таблицы. Столбцы, ячейки, отдельные записи и переходы между листами остаются неподтверждёнными. OCR передаёт текст и геометрию, оставляя интерпретацию записей последующим модулям.
- Используйте уже существующий `POST /api/v1/documents/{document_id}/results/{version_id}/corrections` для ручной правки текста страницы от имени активного исследователя. Запрос содержит `correction_id`, `based_on_sha256` исходной версии и `text`. Правка хранится новой версией, привязанной к исходному результату. Пилотный `review.json` служит для сверки и содержит ссылку на страницу PDF, оценки и координаты.

## Проверка структуры

PaddleOCR PP-StructureV3 предоставляет модели зон, структуры и ячеек. Лёгкую табличную модель SLANet-plus проверили на Windows CPU через RapidTable 2.0.3 и ONNX Runtime. На первом развороте модель пересекает реальные границы столбцов и захватывает поля за пределами таблицы. При ручном выделении левой таблицы часть рамок приблизилась к печатной сетке, но некоторые пересекаются и разрезают рукописные строки. На бледном развороте с наложенным листом модель вернула две рамки, включая область над документом. Эти наблюдения не дают основания публиковать предсказания как структуру документа. Нативные координаты и индексы модели сохранены в [диагностике](pilots/ocr-06/layout-diagnostic.json). [PaddleOCR PP-StructureV3](https://www.paddleocr.ai/main/en/version3.x/pipeline_usage/PP-StructureV3.html) · [RapidTable](https://github.com/RapidAI/RapidTable) · [SLANet-plus и SHA-256](https://raw.githubusercontent.com/RapidAI/RapidTable/main/rapid_table/default_models.yaml)

Kraken поддерживает сегментацию по базовым линиям, области и отдельные модели порядка чтения. Для восстановления ячеек и записей на этих листах понадобилась бы отдельная проверка пригодности моделей. Kraken в этом пилоте не запускался. [Инференс Kraken](https://kraken.re/main/user_guide/inference.html) · [Порядок чтения Kraken](https://kraken.re/7.1/user_guide/training_reading_order.html)

## Реальный пилот

Из PDF Государственного архива Тернопольской области взяты шесть сканов одной архивной единицы, ф. 37, оп. 2, д. 193, часть 12. Номера ниже обозначают позиции в PDF. На сканах 1–2 видны продолжающаяся нумерация записей и переход к свободному рукописному тексту. Сканы 19–21 проверяют последовательность соседних разворотов. На скане 16 часть таблицы закрыта наложенным листом, чернила местами бледные. [Архивный PDF](https://archives.te.gov.ua/media/uploads/fond37/%D1%84-37%2C_%D0%BE%D0%BF-2%2C_%D1%81%D0%BF%D1%80._193_%D1%87%D0%B0%D1%81%D1%82%D0%B8%D0%BD%D0%B0_12_%D1%81%D1%82%D0%BE%D1%80._498-542.pdf)

| Скан | OCR-области | Текст с пометкой | Области без текста |
| --- | ---: | ---: | ---: |
| 1 | 126 | 14 | 1 |
| 2 | 77 | 14 | 1 |
| 16 | 37 | 10 | 2 |
| 19 | 147 | 17 | 1 |
| 20 | 159 | 23 | 1 |
| 21 | 140 | 15 | 1 |
| Всего | 686 | 93 | 7 |

Все шесть сканов дали частичные результаты. Прогон выполнен на Windows с Python 3.12.14, RapidOCR 3.10.0, ONNX Runtime 1.24.4, PyTorch 2.10.0+cpu и Torchvision 0.25.0+cpu. Время на скан вместе с загрузкой модели составило 5,15–6,52 с. Три CPU-прогона совпали по тексту, координатам, оценкам, порядку страниц и пометкам. Цифры характеризуют выход конвейера. В машинном тексте встречаются `ъ`, `і`, `ѣ`, но правильность их чтения на этих листах не измерялась. [Результат документа для сверки](pilots/ocr-06/review.json) · [Манифест источников](pilots/ocr-06-sources.json)

## Воспроизведение и оценка

1. Установите CPU-зависимости и закреплённые веса OCR-05. При настройке веб-сервиса укажите в существующем `OCR_CATALOG_PATH` файл `profiles/ocr-06-revision.json` и выберите `OCR_PROFILE=revision-list-cpu`. Для смешанных документов Python API позволяет задавать профиль каждой странице. Встроенный веб-конвейер читает один профиль из настроек. [Установка OCR-05](OCR-05-report.md)
2. Скачайте архивный PDF по ссылке из [манифеста](pilots/ocr-06-sources.json) и сверьте `pdf_sha256`. Разверните выбранные страницы в PNG с Poppler 26.07.0. Координаты относятся к неизменным входным PNG. При другой версии растрирования могут измениться PNG и контрольные суммы.

   ```powershell
   New-Item -ItemType Directory -Force LOCAL_DATASET/scans
   pdftoppm -f 1 -l 2 -scale-to 2500 -png LOCAL_DATASET/archive.pdf LOCAL_DATASET/scans/sheet
   pdftoppm -f 16 -l 16 -scale-to 2500 -png LOCAL_DATASET/archive.pdf LOCAL_DATASET/scans/sheet
   pdftoppm -f 19 -l 21 -scale-to 2500 -png LOCAL_DATASET/archive.pdf LOCAL_DATASET/scans/sheet
   python examples/genealogy-service/services/recognition/pilots/revision_lists.py --dataset LOCAL_DATASET --weights LOCAL_WEIGHTS --output NEW_RUN
   ```

3. Для воспроизведения диагностики установите `rapid-table==2.0.3` и `tqdm` (используется библиотекой). Возьмите `slanet-plus.onnx` из [каталога модели](https://raw.githubusercontent.com/RapidAI/RapidTable/main/rapid_table/default_models.yaml). Скрипт принимает только локальный файл и сверяет его SHA-256.

   ```powershell
   python examples/genealogy-service/services/recognition/pilots/revision_layout_probe.py --dataset LOCAL_DATASET --model slanet-plus.onnx --output LAYOUT_DIAGNOSTIC.json
   ```

4. Поместите `NEW_RUN/samples` в `LOCAL_DATASET/samples` рядом со сканами. Все карточки созданы со статусом `missing_reference`. Для будущей оценки добавьте независимые ручные транскрипции и явно зарегистрируйте утверждённые эталоны через `experiments.ocr_benchmark.register_reviewed`. Для оценки областей потребуется также проверенная геометрия и порядок. Оба трека уже проверены на результатах пилота и вернули `NOT_EVALUATED` без входных ошибок. [Документация оценщика](../../../../experiments/ocr_evaluation/README.md)

   ```powershell
   python -m experiments.ocr_evaluation.cli --benchmark-root LOCAL_DATASET --results NEW_RUN/results --track page --output EVAL_PAGE
   python -m experiments.ocr_evaluation.cli --benchmark-root LOCAL_DATASET --results NEW_RUN/results --track regions --output EVAL_REGIONS
   ```

## Автоматические проверки

- Полный pytest — 331 пройдено, 3 опциональных проверки прежних OCR-провайдеров пропущены.
- API версионирования ручной правки — тест пройден на SQLite, вариант PostgreSQL пропущен.
- Ruff, форматирование, `git diff --check` и DevBridge `stub-demo` прошли.
