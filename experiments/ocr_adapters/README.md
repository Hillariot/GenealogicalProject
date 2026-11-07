> B-01+B-02: runtime вынесен в устанавливаемый `genealogy-ocr`.
> Сначала из корня установите `python -m pip install ./examples/genealogy-service/services/recognition`.
> Старые импорты adapters/recognition_interface сохранены как compatibility facade.
> Исторические описания ниже относятся к исходному эксперименту; текущий runtime не импортирует DevBridge или tests.

# Универсальные OCR-адаптеры для локального benchmark

Базовые экспериментальные адаптеры: **Tesseract 5 CLI (`rus`)**, **PaddleOCR 3.x Python API (Cyrillic PP-OCRv5 mobile + mobile detector)** и **EasyOCR Python API (`ru`, CRAFT + cyrillic_g2)**. Собственных OCR-алгоритмов нет. Production API, очередь, src/devbridge и общие контракты не меняются.

Дополнительно доступны [HTR/VLM-адаптеры TrOCR RU и Qwen3-VL-2B](HTR_VLM.md) с локальными весами и строгим режимом транскрипции. Их реальный инференс ещё не выполнялся.

## Зависимость от задачи 02 и интерфейс

Контракт задачи 02 существует: [Result и валидация](../../tests/ocr_benchmark/benchmark.py), [JSON Schema v1.0](../../tests/ocr_benchmark/schemas/result.schema.json). Импортируется **та же Pydantic-модель Result**, новый параллельный формат результата не создаётся. Запуск из корня checkout с установленным DevBridge; модуль использует tests.ocr_benchmark как обязательную зависимость исследовательского инструмента, не как production-библиотеку.

```python
from pathlib import Path
from experiments.ocr_adapters.adapters import EngineConfig, run_ocr
from tests.ocr_benchmark.benchmark import load_sample

root = Path("tests/ocr_benchmark").resolve()
sample = load_sample(root / "samples/newspaper/newspaper_01.json", root)
config = EngineConfig(engine="tesseract", weights="tesseract", device="cpu", timeout_seconds=120)
result = run_ocr(sample, root, config, Path("experiments/ocr_adapters/weights").resolve())
print(result.model_dump_json(indent=2))
```

Пример требует **зарегистрированного sample JSON**; имя здесь иллюстративное, этот файл не создаётся автоматически. Новые реальные фотографии/чужой manifest.json не превращаются в образцы и approved-эталоны автоматически. Сначала зарегистрировать образцы по [инструкции benchmark](../../tests/ocr_benchmark/README.md), указать размеры и SHA-256, оставить missing_reference, если эталон не подготовлен. Распознавание не требует approved: оно создаёт прогноз, а не количественную оценку.

Входы JPEG/PNG/TIFF проверяются по байтам SHA-256 и декодированным размерам. Адаптеры обрабатывают один растр/один кадр: многостраничный TIFF предварительно разделить [модулем подготовки](../image_preparation/README.md), RGB8/grayscale подготовить там же. Структурный SVG benchmark не является OCR-входом. Временный RGB8 PNG сохраняет декодированные пиксели без EXIF-поворота; его effective_input_sha256 и операция кодирования записываются в configuration. Оригиналы и транскрипции не открываются на запись.

## Установка отдельно от inference

Основные зависимости DevBridge не расширены. Установить выбранный backend в экспериментальное окружение, а не в production. Для разных CUDA/framework-конфигураций предпочтительны отдельные venv и отдельные CLI-запуски; не импортируются и не устанавливаются все движки без выбора.

```text
python -m pip install -e .
python -m pip install -r experiments/ocr_adapters/requirements-tesseract.txt
```

Tesseract требует **отдельно установленный CLI Tesseract 5** (не Python-пакет с похожим именем), доступный в PATH или указанный как executable в конфиге. Установка и сборка: [официальная документация](https://tesseract-ocr.github.io/tessdoc/Installation.html). Команда --version проверяется адаптером; библиотека не ищет и не устанавливает бинарный файл автоматически.

Для PaddleOCR CPU:

```text
python -m pip install -r experiments/ocr_adapters/requirements-paddleocr.txt
```

Требуется PaddleOCR >=3.2,<4 и подходящий CPU PaddlePaddle 3.x. Адаптер использует **API 3.x**, а не старое ocr.ocr из 2.x. Параметры локальных моделей и результат .json проверены по официальным документации/исходникам; конкретная установленная комбинация framework/кодеков требует отдельного реального smoke-теста.

Для EasyOCR CPU:

```text
python -m pip install -r experiments/ocr_adapters/requirements-easyocr.txt
```

EasyOCR использует PyTorch. CPU — поведение по умолчанию независимо от наличия GPU. Для явного CUDA-запуска установить совместимые GPU-сборки по официальным инструкциям [PaddlePaddle](https://www.paddlepaddle.org.cn/en/install/quick) или [PyTorch](https://pytorch.org/get-started/locally/); для Paddle заменить CPU paddlepaddle соответствующей GPU-сборкой, не ставить обе одновременно. Конфиг device=cuda:N принимается только для Paddle/Easy; доступность и индекс GPU проверяются до создания Reader/pipeline. При недоступной GPU возвращается failed; скрытого CPU fallback нет. Tesseract-адаптер поддерживает только CPU.

Версии в requirements — диапазоны совместимого API, не lock-файл и не доказательство точности. Сохранить точные версии окружения, wheelhouse/lock при необходимости; фактические версии движка/framework записываются в результат.

## Явная подготовка весов

Обычный import не импортирует easyocr/paddleocr/torch/paddle, не создаёт Reader и не скачивает веса. **Inference также не скачивает веса**: локальные файлы обязательны и предварительно хешируются. Отдельной автоматической команды download в этом модуле нет; подготовку контролирует пользователь.

Ожидаемое дерево под --weights-root:

```text
weights/
  tesseract/rus.traineddata
  paddleocr/detector/inference.yml
  paddleocr/detector/inference.json       # или inference.pdmodel
  paddleocr/detector/inference.pdiparams
  paddleocr/recognizer/inference.yml
  paddleocr/recognizer/inference.json    # или inference.pdmodel
  paddleocr/recognizer/inference.pdiparams
  easyocr/craft_mlt_25k.pth
  easyocr/cyrillic_g2.pth
```

1. Tesseract: осознанно загрузить rus.traineddata из [официального tessdata_best](https://github.com/tesseract-ocr/tessdata_best) либо tessdata_fast, закрепив revision. Adapter использует --oem 1 и явно --tessdata-dir; osd/английские веса для выбранного psm 3…11 или 13 (psm=12 с OSD явно отклоняется) не нужны. Профильные сторонние веса не подменяются автоматически обычным rus.
2. Paddle: отдельно получить inference-файлы из официальных карточек [PP-OCRv5_mobile_det](https://huggingface.co/PaddlePaddle/PP-OCRv5_mobile_det) и [cyrillic_PP-OCRv5_mobile_rec](https://huggingface.co/PaddlePaddle/cyrillic_PP-OCRv5_mobile_rec). Проверяется Global.model_name каждого inference.yml; неверные/неполные каталоги отклоняются до инициализации pipeline. Не брать текущую модель по умолчанию вместо кириллической.
3. EasyOCR: из официальных release-ссылок в [config.py](https://github.com/JaidedAI/EasyOCR/blob/master/easyocr/config.py) осознанно загрузить архивы [CRAFT](https://github.com/JaidedAI/EasyOCR/releases/download/pre-v1.1.6/craft_mlt_25k.zip) и [cyrillic_g2](https://github.com/JaidedAI/EasyOCR/releases/download/v1.6.1/cyrillic_g2.zip), извлечь только ожидаемые файлы в локальную папку. Сам Reader также проверяет штатные MD5 и откажет при повреждённых весах с download_enabled=False.

Для управляемой загрузки Paddle при отдельно установленном Hugging Face CLI можно **явно** выполнить (EXACT_COMMIT заменить проверенным revision):

```text
hf download PaddlePaddle/PP-OCRv5_mobile_det --revision EXACT_COMMIT --local-dir experiments/ocr_adapters/weights/paddleocr/detector
hf download PaddlePaddle/cyrillic_PP-OCRv5_mobile_rec --revision EXACT_COMMIT --local-dir experiments/ocr_adapters/weights/paddleocr/recognizer
```

Это отдельные сетевые действия пользователя, не шаг импорта/распознавания. См. [официальный hf download](https://huggingface.co/docs/huggingface_hub/guides/cli). Проверить лицензии и источник каждого файла: условия кода и весов не тождественны, особенно для EasyOCR/CRAFT — см. [реестр](../../docs/ocr/third_party_inventory.md). Сами веса не включены в репозиторий; experiments/ocr_adapters/weights исключён из Git.

При запуске EasyOCR явно получает download_enabled=False, локальный model_storage_directory, отдельный временный user_network_directory, gpu=False на CPU, quantize=False, workers=0. Paddle получает оба локальных model_dir и выключенные orientation/unwarping/textline orientation, чтобы не подтягивать дополнительные модели. В worker перед импортом framework выставляются offline-параметры и блокируются Python socket connect/create_connection/connect_ex. Это защита от неожиданных Python-загрузок, **не OS sandbox для произвольного нативного кода**; автономность конкретного окружения подтвердить отдельно. Подготовка зависимостей/весов выполняется до offline-теста.

## CLI: один или несколько движков на наборе

```text
python -m experiments.ocr_adapters.cli --benchmark-root tests/ocr_benchmark --weights-root experiments/ocr_adapters/weights --config experiments/ocr_adapters/configs/cpu.json --engine tesseract --output tests/ocr_benchmark/runs/local-tesseract-001
```

Повторить --engine для нескольких backend либо опустить фильтр для всех из конфига:

```text
python -m experiments.ocr_adapters.cli --benchmark-root tests/ocr_benchmark --weights-root experiments/ocr_adapters/weights --config experiments/ocr_adapters/configs/cpu.json --engine paddleocr --engine easyocr --image-id newspaper_01 --output tests/ocr_benchmark/runs/local-python-engines-001
```

--image-id можно повторять; по умолчанию берутся все зарегистрированные samples/CATEGORY/*.json. Отсутствующий ID — ошибка, не молчаливый пустой запуск. Выбор одного engine не импортирует остальные. configs/gpu.explicit.json — пример **явного** device=cuda:0, не автоматическое обнаружение/переключение.

--output обязан быть новым каталогом. Результаты: ENGINE-IMAGE_ID.json непосредственно в каталоге run, поэтому существующий benchmark validator обнаружит их через runs/*/*.json. Все файлы соответствуют прежнему result.schema.json. Другие данные, references и исходные sample JSON не меняются. Для сравнения нескольких конфигураций одного engine использовать разные run-каталоги.

Коды: 0 — все selected runs success, 1 — есть partial/failed, 2 — неверный CLI/config/набор или уже существующий output. Сбой одного engine/страницы сохраняется в его Result и не останавливает остальные. До запуска проверяется корректность выбранных зарегистрированных образцов. Суммарный счётчик выводится в stdout, технические start/finish/failure-события — через logging в stderr; распознанный текст намеренно не пишется в журнал. Диагностика framework ограничена последними 4000 символами stderr.

## Как сохраняются нативные данные без изменения контракта

Result по-прежнему содержит engine, model_id, model_version, image_id/image_sha256/synthetic, recognized_text, regions, runtime, device, configuration, status/errors. **Confidence в Region v1.0 нет**, bbox обязателен. Поэтому метаданные размещаются в разрешённом configuration, без добавления полей в схему:

- observations — fragment_id, текст/reading_order, исходные confidence, native_bbox и polygon; region_id связывает с Result.regions, если геометрия представима.
- confidence=null означает отсутствие оценки, а не 0. Число 0, если его действительно выдал engine, сохраняется. Tesseract -1 трактуется как unavailable, структурные TSV-строки не становятся словами.
- Координаты в regions — нативный прямоугольник либо явно описанная axis-aligned оболочка полигона с floor/ceil. Полигон сохраняется. Отсутствующая геометрия остаётся null в observations; фиктивных bbox на всю страницу нет, в regions такой фрагмент не добавляется.
- Непредставимая/выходящая за растр геометрия не исправляется молча: текст и исходные данные сохраняются, regions не получает ложных координат, status=partial с ошибкой. Повреждённый формат API — failed.
- Порядок — порядок, возвращённый движком. Никакой собственной сортировки колонок/алгоритма layout нет; для газет использовать ручные колонки подготовки. Для Tesseract reading_order относится к словам TSV, а recognized_text берётся из **нативного TXT**, не реконструируется собственным алгоритмом.
- Для Paddle/Easy recognized_text — соединение нативных фрагментов переносами строки, без нормализации орфографии и исправлений. Сегментация этих API не означает одинаковую единицу с Tesseract words.
- Tesseract confidence имеет нативную шкалу 0…100, Paddle/Easy — 0…1; confidence_scale подписана. Не считать их откалиброванными вероятностями и не сравнивать как единую метрику.

model_id обозначает выбранное семейство, model_version=sha256:... — digest реального инвентаря локальных весов; configuration.weights_sha256 хранит соответствие относительных имён SHA-256. Для Paddle хешируются inference.yml, inference.pdiparams и имеющиеся inference.json/inference.pdmodel каждого из двух каталогов; README и служебный .cache загрузчика не входят в идентификатор. Изменение любого учитываемого файла меняет идентификатор. Это идентификация артефактов, не доказательство качества/происхождения. При отсутствии весов model_version=unavailable. engine_version фактически измеряется CLI/package metadata, runtime_versions содержит framework. При неудаче до инициализации engine_version=unavailable, не выдуманная версия.

runtime.seconds включает подготовку, загрузку модели и запуск нового процесса, includes_model_loading=true. Кэшированного inference нет: каждый Python run использует новый worker и снова загружает модель, что может быть медленно. timeout_seconds ограничивает worker с импортом/init/inference либо суммарные Tesseract --version + OCR; проверка входа/хеширование весов до процесса в этот лимит не входят. subprocess.run без shell завершает дочерний процесс по timeout; потоками тяжёлая модель не «прерывается». Worker не запускает внешних серверов, workers=0 у Easy предотвращает дополнительные data-loader процессы.

GPU используется только после явного device=cuda:N и проверки framework; при failed поле device отражает **запрошенное** устройство и не доказывает выполнение на GPU. CPU-флаг передаётся явно даже на машине с GPU. Тайм-аут/отсутствие библиотек/весов/повреждение входа — failed, recognized_text=null, regions=[], errors содержит причину. Успешный пустой вывод — строка "", не выдуманная транскрипция.

## Проверки и текущий статус

Фактические результаты и ограничения: [отчёт проверки](VERIFICATION.md).

```text
python -m pytest tests/unit/test_ocr_adapters.py
python -m pytest
python -m ruff check .
python -m ruff format --check .
```

Тесты используют mock официальных Reader/PaddleOCR/subprocess API, локальные **фиктивные** весовые файлы и искусственный PNG; это не обученные модели. Отдельный stub-процесс проверяет реальное завершение по тайм-ауту. Проверяются CPU/offline аргументы, кириллические модели, отсутствие импортов тяжёлых библиотек, confidence/геометрия, canonical JSON Schema, ошибки и продолжение набора. Это тесты связующего кода, не OCR-качества.

**В этой задаче реальные OCR-модели не выполнялись:** в окружении не установлены Tesseract CLI, PaddleOCR/PaddlePaddle, EasyOCR/PyTorch и не подготовлены их реальные веса. Они не скачивались для тестов. Нельзя выдавать mock-транскрипцию «Тестъ» за чтение газеты или заявлять точность/скорость. Следующий этап — отдельный реальный CPU smoke-test после явной установки и подготовки весов, затем сравнение только с approved-эталонами по протоколу задачи 02. Русский язык не доказывает поддержку дореформенной печати/рукописи; ограничения EasyOCR-алфавита сохраняются.

Первичные API-источники: [Tesseract CLI и TSV](https://tesseract-ocr.github.io/tessdoc/Command-Line-Usage.html), [Tesseract параметры TXT/TSV](https://github.com/tesseract-ocr/tesseract/blob/main/src/ccmain/tesseractclass.cpp), [PaddleOCR 3.x и rec_texts/rec_scores/rec_polys](https://www.paddleocr.ai/main/en/version3.x/pipeline_usage/OCR.html), [PaddleOCR конструктор](https://github.com/PaddlePaddle/PaddleOCR/blob/main/paddleocr/_pipelines/ocr.py), [EasyOCR Reader/readtext](https://www.jaided.ai/easyocr/documentation/), [исходник EasyOCR](https://github.com/JaidedAI/EasyOCR/blob/master/easyocr/easyocr.py).
