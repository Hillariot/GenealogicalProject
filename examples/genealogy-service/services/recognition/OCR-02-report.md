# OCR-02 — провайдеры OCR и проверка на CPU

Проверено 13 ноября 2026 года на Windows x64, Python 3.12.14. Ветка `devbridge/codex/OCR-02` основана на `main` (`ac840de155e01acae23be4946ebe554412e7d83a`) и включает рабочие изменения OCR-01. Они перенесены без локальной истории DevBridge.

## Сравнение

| Вариант | Возможности и ограничения | Решение |
| --- | --- | --- |
| **Tesseract 5 + `rus.traineddata`** | Действующий основной провайдер. Локальный CPU, русский печатный текст, TXT и TSV с блоками, строками, словами, геометрией и оценками слов. Русские веса общего назначения. Качество дореформенной печати, сложных колонок и рукописей в проекте не подтверждено. [Код и документация](https://github.com/tesseract-ocr/tesseract) · [Модели tessdata_fast](https://github.com/tesseract-ocr/tessdata_fast/tree/4.1.0) | Сохранён в качестве основного. |
| **PaddleOCR** | В репозитории уже есть адаптер PP-OCRv5 mobile с кириллическим recognizer и локальным PaddlePaddle. Выдаёт текстовые строки, их геометрию и оценки. На CPU доступен по документации поставщика. Код PaddlePaddle и официальные веса выбранного PP-OCRv5 опубликованы под Apache-2.0. Для действующего профиля нет измерений на русской исторической рукописи. [Код PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR) · [Документация OCR API](https://github.com/PaddlePaddle/PaddleOCR/blob/main/docs/version3.x/pipeline_usage/OCR.en.md) | Сохранён существующий адаптер. Поддержка Windows CPU в этой задаче проверена для выбранного ONNX-провайдера ниже. |
| **Kraken** | Система для исторических источников, включая рукописи. Поддерживает разметку и порядок чтения, форматы ALTO/PAGE XML, координаты слов. Проект документирует Linux и macOS. Применимость к русским архивным материалам зависит от модели и её лицензии. [Kraken](https://github.com/mittagessen/kraken) | Кандидат для отдельной проверки в Linux с подходящими весами. |
| **RapidOCR + ONNX Runtime** | Отдельный провайдер исполнения. Использует PP-OCRv6 small для детекции и кириллическую PP-OCRv6 tiny Metrika Labs для распознавания. Выдаёт строки, четырёхугольники и оценки. Карточка модели указывает поддержку русского печатного текста и разборчивого почерка, с ограничениями для скорописи. [API RapidOCR](https://rapidai.github.io/RapidOCRDocs/main/en/install_usage/rapidocr/usage/) · [Карточка кириллической модели](https://huggingface.co/metrika-labs/PP-OCRv6_tiny_rec_cyrillic_onnx) | Добавлен как опциональный CPU-профиль. Оба провайдера проверены в одном окружении. |

В проекте также доступны EasyOCR (CRAFT + `cyrillic_g2`), экспериментальный TrOCR RU для заранее выделенной строки и Qwen3-VL-2B для транскрипции. OCR-02 не добавляет доказательств качества этих профилей. Опциональные исходные модели и условия их распространения перечислены в `docs/ocr/third_party_inventory.md`.

## Интеграция

Расширен существующий каталог `EngineConfig`. Вход, проверка SHA-256, временное преобразование Pillow и обработка тайм-аутов общие для провайдеров. RapidOCR запускается в существующем изолированном subprocess, использует ONNX Runtime CPU и два локальных файла. На вход передаётся локальный PNG. Для обычного запуска нужен extra `rapidocr`. Рабочий процесс проверяет наличие обоих файлов до инференса, блокирует Python-сетевые подключения и использует абсолютные пути к проверенным моделям. Классификация направления строки отключена.

Экспортированная экспериментальная схема `RecognitionOutcome` синхронизирована добавлением значения `rapidocr` в enum профиля. Существующие `Result`, `PageOutcome` и `DocumentOutcome` сохраняют нативную историю, модель, SHA-256 её файлов, версию библиотеки, время работы, ошибки и все попытки. OCR-01 приводит выбранный результат к общей структуре. RapidOCR выдаёт строки, а их прямоугольники рассчитываются существующим преобразованием четырёхугольника в `bbox`. Блоки Tesseract сохраняются. У RapidOCR нет выходных блоков, поэтому они отсутствуют в его результате. Оценки строк RapidOCR уже в диапазоне 0–1 и сохраняются без калибровки. `--normalized` добавляет `ocr-result.json` рядом с прежним `result.json`.

Переключение включается явным `allow_fallback` и именем `fallback_model` в `PageRequest`. После технического сбоя выполняется одна резервная попытка. Причина сбоя, провайдеры и `fallback_after_technical_failure` видны в истории исходного результата, а OCR-01 показывает выбранного провайдера. Частичный вывод и отказ проверки версии модели сохраняют существующую семантику. Backend выбирает основной профиль через конфигурацию, его текущий запрос не передаёт параметры резерва. Резерв проверен на уровне OCRService и доступен через OCR CLI.

## Лицензии и происхождение

| Компонент | Лицензия и источник |
| --- | --- |
| RapidOCR 3.10.0 и PaddleOCR | Apache-2.0. [Метаданные RapidOCR](https://pypi.org/project/rapidocr/3.10.0/) · [PaddleOCR LICENSE](https://github.com/PaddlePaddle/PaddleOCR/blob/main/LICENSE) |
| PP-OCRv6 small detector ONNX | Apache-2.0. RapidOCR публикует происхождение конверсии и SHA-256 `090f04abcd9d9a7498bc4ebf677e4cb9bdce1fe4197ddb7e529f1ef44e1ff94f`. [Уведомление RapidOCR](https://rapidai.github.io/RapidOCRDocs/main/en/model_licenses/) |
| Metrika Labs Cyrillic tiny ONNX | Apache-2.0, ревизия `97605e1`, SHA-256 `d804d23767efd82e188f591d77589d213d102a759785436c89ae6afb88721d05`. Издатель публикует LICENSE и NOTICE. [Файлы модели](https://huggingface.co/metrika-labs/PP-OCRv6_tiny_rec_cyrillic_onnx/tree/main) |
| ONNX Runtime 1.24.4 | MIT. [LICENSE](https://github.com/microsoft/onnxruntime/blob/v1.24.4/LICENSE) · [ThirdPartyNotices](https://github.com/microsoft/onnxruntime/blob/v1.24.4/ThirdPartyNotices.txt) |
| Tesseract CLI и `rus.traineddata` | Apache-2.0, веса tessdata_fast 4.1.0, SHA-256 `e16e5e036cce1d9ec2b00063cf8b54472625b9e14d893a169e2b0dedeb4df225`. [Tesseract LICENSE](https://github.com/tesseract-ocr/tesseract/blob/main/LICENSE) · [tessdata_fast LICENSE](https://github.com/tesseract-ocr/tessdata_fast/blob/4.1.0/LICENSE) |
| Kraken | Apache-2.0 для кода. Для моделей из каталога проверяется лицензия конкретной записи. [Kraken LICENSE](https://github.com/mittagessen/kraken/blob/main/LICENSE) |

Метаданные установленных Python wheels проверены локально. OpenCV 5.0.0.93, Requests и FlatBuffers указывают Apache-2.0. PyYAML, pyclipper, six, colorlog, charset-normalizer и urllib3 указывают MIT. Pillow 13.0.0 указывает MIT-CMU. Shapely, OmegaConf, Colorama, idna, SymPy, mpmath и protobuf используют BSD-лицензии. NumPy 2.5.4 публикует выражение `BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0`. Packaging указывает Apache-2.0 или BSD-2-Clause. Certifi использует MPL-2.0, tqdm указывает MPL-2.0 и MIT. При распространении wheels или моделей сохраняются применимые лицензии и уведомления из соответствующих дистрибутивов, включая вложенные уведомления NumPy, OpenCV, ONNX Runtime и Shapely. В репозитории поставляются адаптер и конфигурация. Веса, бинарники и результаты проверки хранятся локально вне отслеживаемых файлов.

## Проверка

- Реальный запуск OCRService на CPU. Tesseract `5.5.3.20260724` и RapidOCR `3.10.0` с ONNX Runtime `1.24.4` распознали `tests/ocr_benchmark/images/newspaper_01.jpg`. Резерв после отсутствующего исполняемого файла Tesseract выполнился на RapidOCR и сохранил обе попытки.
- Реальный документный CLI-прогон использовал один и тот же газетный фрагмент как два входа для сравнения движков. Запрос передавал страницы в обратном порядке. Нормализованный JSON отсортировал их по номерам. Tesseract выдал 4 блока, 11 строк и 32 слова, RapidOCR выдал 11 строк. SHA-256 изображения сохранился. Сохранённые `result.json` и `ocr-result.json` повторно валидированы.
- Тесты охватывают отображение ответа API RapidOCR, отсутствие файлов, тайм-аут, CPU-конфигурацию, нормализованный JSON CLI при ошибке и реальный опциональный CPU-сценарий. Unit-тесты работают с тестовыми объектами и без загрузки весов.
- Данные газетного прогона показывают работоспособность и структуру вывода. Для сравнения точности нужны утверждённые эталоны и отдельная выборка рукописей. Тестовый Backend с PostgreSQL/Redis и Linux CPU в OCR-02 не запускались.

Корневой набор pytest: 325 пройдено, один опциональный CPU-тест пропущен. В отдельном прогоне с локальными весами прошли все 5 тестов провайдеров, включая этот CPU-тест. Ruff check, Ruff format, git diff --check и DevBridge stub-demo прошли.
