# OCR-05 — распознавание метрических книг

Добавлен локальный CPU-профиль `metric-book-cpu` для `metric_book`. Он использует существующие `OCRService`, CLI, воркер и проекцию OCR-01. Исходный скан сохраняет байты и SHA-256. Для анализа создаётся временный PNG той же ширины и высоты. Поставщики OCR выбираются через существующий каталог.

## Выбор модели

| Вариант | Применимость |
| --- | --- |
| Tesseract `rus` / Iskra `orus` | Профили для печати, включая дореформенную. Отдельной проверенной поддержки архивного почерка в проекте не было. |
| PaddleOCR / существующий RapidOCR | Есть кириллические модели для печатного и смешанного текста. Модель Metrika Labs описывает поддержку разборчивого рукописного текста и ограничения для скорописи. Повторно использован детектор RapidOCR PP-OCRv6 small. [PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR) · [Модель Metrika Labs](https://huggingface.co/metrika-labs/PP-OCRv6_tiny_rec_cyrillic_onnx) |
| Kraken | Готовый инструмент сегментации и распознавания, для которого опубликована модель с исторической кириллицей. Для запуска нужен отдельный набор средств сегментации и окружение, соответствующее документированным платформам Kraken. Эта комбинация не запускалась в проверенном Windows-окружении. [Kraken](https://github.com/mittagessen/kraken) · [Карточка модели](https://zenodo.org/records/21788410) |
| CRNN-CTC Russian / Polyscriptor | Построчная модель обучалась в том числе на русских приходских книгах XIX века. Словарь включает `ѣ`, `і`, `ѳ` и `ъ`. Готовый модуль инференса прошёл локальный прогон на Windows CPU. [Карточка модели](https://huggingface.co/achimrabus/crnn-ctc-russian) · [Polyscriptor](https://github.com/achimrabus/polyscriptor) |

Лицензии кода и весов проверены отдельно. Polyscriptor и ONNX Runtime используют MIT, PyTorch и Torchvision — BSD-3-Clause, RapidOCR — Apache-2.0. Веса CRNN-CTC Russian и детектор PP-OCRv6 small ONNX опубликованы под Apache-2.0. Файлы Polyscriptor устанавливаются локально из фиксированного коммита с его уведомлением MIT. Модель загружается в режиме PyTorch `weights_only`. [Polyscriptor](https://github.com/achimrabus/polyscriptor#-license) · [RapidOCR](https://github.com/RapidAI/RapidOCR) · [Лицензии моделей RapidOCR](https://rapidai.github.io/RapidOCRDocs/main/en/model_licenses/) · [CRNN-CTC Russian](https://huggingface.co/achimrabus/crnn-ctc-russian) · [ONNX Runtime](https://github.com/microsoft/onnxruntime/blob/main/LICENSE) · [PyTorch](https://github.com/pytorch/pytorch/blob/main/LICENSE) · [Torchvision](https://github.com/pytorch/vision/blob/main/LICENSE)

## Поведение

- RapidOCR выделяет области, Polyscriptor читает соответствующие вырезки. Сохраняются оригинальная строка, нативная оценка CTC, порядок детектора и прямоугольник в пикселях исходного JPEG. Нативные четырёхугольники остаются в полном результате. Распознанные символы записываются без орфографических исправлений.
- Непустая строка с оценкой ниже 0,8 получает `review_required`. Область с пустым ответом или ошибкой распознавания получает `unrecognized`. Она остаётся в результате с идентификатором и доступными координатами. При отсутствии детекций страница сохраняется как частичный результат с пустым текстом. Порог задан для ручной проверки и не является оценкой точности.
- Доступны строки и области в пределах возможностей детектора. Развороты обрабатываются целиком с порядком детектора. Разделение ячеек, восстановление порядка чтения таблицы и полнота детекции требуют ручной сверки. Примечание об этом входит в результат страницы. Маршруты и хранилище API переиспользуются. Необязательные поля проверки отсутствуют в старых результатах.
- API использует текущий глобальный `OCR_PROFILE`. Для метрических книг включается `metric-book-cpu`. Для смешанного потока выбор профиля по типу документа доступен через `PageRequest.model` в Python API. Профиль метрических книг отклоняет другие типы страниц.

## Пилот на исторических сканах

Четыре опубликованных JPEG обработаны как четыре самостоятельных документа по одной странице. Размеры, SHA-256, описание, архивная ссылка при наличии и исходные URL записаны в [каталоге источников](pilots/ocr-05-sources.json) и карточках образцов. Оригиналы и веса хранятся отдельно. Режим использует Python 3.12.14, RapidOCR 3.10.0, ONNX Runtime 1.24.4, PyTorch 2.10.0+cpu и Torchvision 0.25.0+cpu.

| Скан | Области | Текст с пометкой | Пустые области | Время с загрузкой |
| --- | ---: | ---: | ---: | ---: |
| Фрагмент записи о рождении и крещении | 19 | 11 | 2 | 3,88 с |
| Табличный раздел о родившихся | 92 | 12 | 7 | 6,47 с |
| Табличный разворот о браке | 93 | 22 | 1 | 5,85 с |
| Табличный разворот о смерти и погребении | 54 | 13 | 0 | 5,44 с |

Все четыре страницы получили частичный результат. В машинном тексте трёх табличных разворотов встречается `ъ`. На этих четырёх сканах модель не вывела `ѣ`, `і` и `ѳ`; отдельный тест проверяет их сохранение при передаче в OCR-01. На фрагменте с наклонным почерком и на табличных разворотах видны ошибки чтения. Результаты двух прогонов совпали по тексту, координатам, оценкам и пометкам. Числа в таблице описывают выход конвейера; полноту детекции, CER и WER пока не измеряли.

[Результаты для ручной проверки](pilots/ocr-05/review) содержат ссылки на оригинальные JPEG. [Канонические результаты](pilots/ocr-05/results) подходят для существующего оценщика. [Карточки образцов](pilots/ocr-05/samples/metric_book) имеют `missing_reference`; транскрипции и утверждения в них пусты. Оценщик запущен с треками `page` и `regions`. Оба вернули `NOT_EVALUATED` без входных ошибок.

## Воспроизведение и будущая оценка

1. Установите CPU-версии PyTorch и Torchvision из [официального индекса](https://download.pytorch.org/whl/cpu), затем пакет распознавания с дополнительными зависимостями. Команды выполняются из корня репозитория в отдельном Python-окружении.

   ```powershell
   python -m pip install --index-url https://download.pytorch.org/whl/cpu "torch==2.10.0" "torchvision==0.25.0"
   python -m pip install -e "./examples/genealogy-service/services/recognition[metric]"
   ```

2. Положите исходные JPEG по путям `scans/` внутри `LOCAL_DATASET`, используя `original_uri` и SHA-256 из [каталога](pilots/ocr-05-sources.json). Положите файлы из таблицы ниже в `LOCAL_WEIGHTS/metric`. Профиль сверяет общий хеш набора файлов, а воркер проверяет хеши исполняемых модулей и CRNN-чекпойнта перед их загрузкой.

   | Локальный файл | Источник | SHA-256 |
   | --- | --- | --- |
   | `det.onnx` | [PP-OCRv6 small, RapidOCR 3.10.0](https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/onnx/PP-OCRv6/det/PP-OCRv6_det_small.onnx) | `090f04abcd9d9a7498bc4ebf677e4cb9bdce1fe4197ddb7e529f1ef44e1ff94f` |
   | `best_model.pt` | [CRNN-CTC Russian, закреплённая ревизия](https://huggingface.co/achimrabus/crnn-ctc-russian/tree/ebb5fc91eb44f40f049bafd74bc95f7c0e2b1ee8) | `74482bd0eb8e33b25a197d0452559b888809dd0ae4e014274301a513f553dd32` |
   | `symbols.txt` | [Словарь CRNN-CTC Russian](https://huggingface.co/achimrabus/crnn-ctc-russian/tree/ebb5fc91eb44f40f049bafd74bc95f7c0e2b1ee8) | `2d205bc2214670245eb624112022a153a34fc1c851c0ef45d9c82c7191046716` |
   | `inference_pylaia_native.py` | [Polyscriptor, закреплённый файл](https://raw.githubusercontent.com/achimrabus/polyscriptor/7bec26e626130fe0e53d442b028ecc337ce09eb2/inference_pylaia_native.py) | `7741242bffe248145f57c58533da706812caaf7b86be8455f61348efd283c5a1` |
   | `htr_engine_base.py` | [Polyscriptor, зависимость модуля](https://raw.githubusercontent.com/achimrabus/polyscriptor/7bec26e626130fe0e53d442b028ecc337ce09eb2/htr_engine_base.py) | `53400c6e6dd3f065f549384ad3a31df6e31932a2ed272582e10f8b504e40d56e` |

3. Запустите пилот. Для API используйте `OCR_CATALOG_PATH` с путём к `profiles/ocr-05-metric.json`, `OCR_WEIGHTS_ROOT` с абсолютным путём к весам, `OCR_PROFILE=metric-book-cpu` и `OCR_PYTHON` с путём к интерпретатору с установленным пакетом. OCR-воркер читает локальные файлы.

   ```powershell
   python examples/genealogy-service/services/recognition/pilots/metric_books.py --dataset LOCAL_DATASET --weights LOCAL_WEIGHTS --output NEW_RUN
   ```

4. Для оценки поместите карточки `NEW_RUN/samples` в `LOCAL_DATASET/samples` рядом со сканами. Для измерения CER/WER внесите независимую ручную транскрипцию в отдельную копию карточки, затем зарегистрируйте её через существующий `experiments.ocr_benchmark.register_reviewed` с фактическим утверждением и `reference_digest`. Для оценки областей отдельно подготовьте проверенные координаты, порядок и транскрипции областей. Подробности в [документации оценщика](../../../../experiments/ocr_evaluation/README.md).

   ```powershell
   python -m experiments.ocr_evaluation.cli --benchmark-root LOCAL_DATASET --results NEW_RUN/results --track page --output NEW_EVALUATION
   ```

## Проверки

- Корневой pytest — 330 пройдено, 3 опциональных проверки прежних OCR-провайдеров пропущены.
- API выдачи результатов — 12 пройдено на SQLite, 13 пропущено. Отдельный реальный CPU-прогон проверил новый профиль через публичный `OCRService`.
- Ruff, проверка форматирования и DevBridge `stub-demo` прошли.
