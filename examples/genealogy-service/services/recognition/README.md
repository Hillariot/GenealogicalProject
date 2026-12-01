# genealogy-ocr

Standalone Python 3.12+ OCR adapters. The runtime imports no DevBridge, tests, experiments,
FastAPI or database package. It does not install/download model weights or train models.
The existing stub.py remains a contract demonstration and is not in the distribution.

## Installation

From repository root:

```powershell
python -m venv .verification/ocr-env
.\.verification\ocr-env\Scripts\python.exe -m pip install ./examples/genealogy-service/services/recognition
.\.verification\ocr-env\Scripts\python.exe -m genealogy_ocr --help
```

Mandatory dependencies: Pydantic 2, Pillow 13, PyYAML 6. These match the Backend Pillow range.
Optional extras install only a selected family: `.[paddle]`, `.[easyocr]`, `.[generative]`,
`.[rapidocr]` from this
package directory. CPU/CUDA framework selection and locally provisioned weights are explicit
operator decisions. Real optional model runtimes have not been validated in this environment;
use separate venvs/processes for incompatible framework/CUDA combinations. No hidden CPU/GPU fallback.
Tesseract needs the separate executable (5.x adapter) and local rus.traineddata.
Installing the Python package alone does not supply that executable or weights.

The Pillow <13 experiment requirement was aligned to >=13,<14. Lightweight package/tests run on
Pillow 13; compatibility of real TrOCR/Qwen/Transformers inference still needs validation.

## Page or document API

```python
from pathlib import Path
from genealogy_ocr.api import OCRService, PageRequest, DocumentRequest
from genealogy_ocr.contracts import Profile
from genealogy_ocr.storage import LocalRecognitionStore
import json

# A trusted server-side catalog; clients never choose binary/weights paths.
pkg = Path("examples/genealogy-service/services/recognition")
catalog = {
    k: Profile.model_validate(v)
    for k, v in json.loads(
        (pkg / "profiles/pilot_catalog.json").read_text(encoding="utf-8")
    ).items()
}
service = OCRService(image_root=Path("."), weights_root=Path("LOCAL_WEIGHTS_ROOT"), catalog=catalog)
request = PageRequest.model_validate_json(
    (pkg / "examples/page.request.json").read_text(encoding="utf-8")
)
outcome = service.recognize_page(request)
LocalRecognitionStore(Path("NEW_LOCAL_RESULTS_ROOT")).save(outcome)
# For multiple pages: each page has a distinct processing_id, page_id and page_number.
document = DocumentRequest(document_id=request.source_ids.document_id, pages=[request])
document_outcome = service.recognize_document(document)
```

The example binds the actual repository newspaper_01.jpg bytes and dimensions. Its legacy IDs
identify that local example only; a Backend adapter must supply actual database-owned IDs and
source ownership. No benchmark Sample JSON or reference transcription is required for this API.
PageRequest v1.0 and PageOutcome v1.0 preserve the actual request. Result v1.0 and the legacy
RecognitionRequest/RecognitionOutcome 0.1-experimental remain compatible with existing experiments.

Page inputs contain source/document/page IDs, image ID, relative image path, SHA-256, dimensions,
document type, page number, source description, script/orthography and an explicit model alias.
Source/document/page IDs accept the shared contract's pattern. The processing/image aliases retain
the legacy safe Identifier (letter first, letters/digits/_/-, <=64 chars); generated Backend id_ IDs
fit it. Arbitrary imported IDs may require explicit alias mapping, never silent renaming.

## Provider-neutral output

`document_outcome.to_ocr_result(image_refs={page_id: original_ref})` returns an
`OCRDocumentResult` with pages sorted by page number, text, layout, provider versions and errors.
The optional image reference is supplied by the caller from the original storage. Use
`outcome.to_ocr_page_result(image_ref=original_ref)` for an individual page. Both methods also
work with saved outcomes. See [OCR-01 audit and contract](OCR-01-report.md) for field semantics.

## CLI

From repository root, after preparing the selected executable and local weights:

```powershell
python -m genealogy_ocr --request examples/genealogy-service/services/recognition/examples/page.request.json --catalog examples/genealogy-service/services/recognition/profiles/pilot_catalog.json --image-root . --weights-root LOCAL_WEIGHTS_ROOT --output NEW_RUN_DIRECTORY
# Add --document for a DocumentRequest JSON and --normalized to also write ocr-result.json.
```

Commands also work outside checkout with absolute paths and an installed wheel; the runtime does
not change cwd to a repository. Exit 0 means completed execution, 2 means failed/partial OCR, 1 means
input/configuration/I/O error. A new output directory is reserved, per-page outcomes are stored
under pages/PROCESSING_ID/outcome.json, and result.json contains the page or aggregate result.
Existing directories/results are never overwritten. A failed/interrupted write may leave a reserved
directory for explicit reconciliation; the runtime does not silently delete or reuse it.

Use LocalRecognitionStore.add_correction(TextCorrection(...)) to add a separate correction with
exact attempt ID and based_on_result_sha256. It never rewrites the original result. editor_id is
attribution only, not authentication. There is no correction HTTP API or Backend integration here.

## Подготовка строк исторических документов

Добавьте `--segment-lines` к CLI-команде или передайте `segment_lines=True` в `OCRService`.
В каталоге выберите построчный профиль с `input_scope: "line"`, например TrOCR. Модель
получит отдельные вырезки в порядке чтения. Профили целой страницы и существующий сценарий
GPU-01 с Manuscript работают в прежнем режиме.

Для анализа без OCR используйте `genealogy_ocr.layout.detect_layout(image, document_type)`.
`PageLayout.crops(image)` выдаёт пары из рамки и вырезки исходного изображения.
При распознавании границы областей и строк записываются в `configuration.line_segmentation`,
а координаты распознанных строк доступны и в нормализованном результате. Рамки задаются
четырьмя числами `[left, top, right, bottom]` в пикселях исходного снимка, с исключённым
правым и нижним краем.

Алгоритм использует Pillow и проекции тёмных пикселей. Газетные колонки упорядочиваются
существующим алгоритмом по устойчивым межколоночным промежуткам. В метрических и ревизских
таблицах пересечения длинных горизонтальных и вертикальных линий задают ячейки. Строки
распознаются внутри ячеек, ячейки обходятся слева направо в каждой строке таблицы.
На неразлинованной странице порядок задают горизонтальные ряды.

### B-06.2: пространственная структура и безопасные границы записей

Существующие `detect_layout`, `reading_groups`, построчные crops и провайдеры сохранены.
В `EngineConfig` добавлено необязательное `layout`. Без него профили целой страницы
работают в прежнем режиме. `--segment-lines` по-прежнему включает анализ для line-профилей;
`layout` позволяет настроить этот анализ и включить структурное сопоставление page-профилей.
Новых моделей, зависимостей или автоматической загрузки весов нет.

Пример содержимого локального каталога `LOCAL_LAYOUT_CATALOG.json` для уже существующего
примера PageRequest с `model: "print-cpu-pilot"`:

```json
{
  "print-cpu-pilot": {
    "adapter": {
      "engine": "tesseract",
      "weights": "tesseract",
      "device": "cpu",
      "layout": {
        "adaptive_threshold": true,
        "enhance_contrast": false,
        "auto_deskew": true,
        "max_skew_degrees": 3,
        "threshold_delta": 30,
        "rule_gap": 2
      }
    }
  }
}
```

Подготовьте каталог и локальные веса отдельно. Эта команда описывает последующий реальный
запуск и не означает, что он выполнялся при разработке:

```text
python -m genealogy_ocr --request examples/genealogy-service/services/recognition/examples/page.request.json --catalog LOCAL_LAYOUT_CATALOG.json --image-root . --weights-root LOCAL_WEIGHTS_ROOT --output NEW_RUN_DIRECTORY --normalized
```

Для построчного профиля задайте его существующие engine/input_scope/weights и добавьте
`--segment-lines`. `layout` применим ко всем трём типам документов; выбор типа берётся
из PageRequest/Sample, а не угадывается по изображению.

| Параметр `layout` | По умолчанию | Назначение |
|---|---|---|
| `adaptive_threshold` | false | Локальный фон BoxBlur и разность яркости только для анализа структуры |
| `enhance_contrast` | false | Существующий Pillow autocontrast на отдельном OCR-растре |
| `auto_deskew` | false | Оценка небольшого наклона по проекциям, затем существующий affine-transform |
| `max_skew_degrees` | 3 | Максимум поиска, больше 0 и не больше 5 градусов |
| `threshold_delta` | 30 | Порог структуры, целое 3..80; локальный режим использует max(3, delta/3) |
| `rule_gap` | 2 | Допустимый разрыв штриха разделителя, целое 0..5 пикселей анализа |

Геометрический анализ ограничен стороной 1600 пикселей, оценка наклона — 600.
Угол выбирается с шагом 0,25 градуса только при улучшении концентрации строк более 5%;
пик на границе диапазона отклоняется. Пустая/неубедительная оценка сохраняет угол 0.
Растр расширяется при повороте, чтобы не обрезать края. Исходный файл не меняется.
Потенциально меняющие OCR-пиксели contrast/deskew включаются явно. Нельзя одновременно
включить подготовку пикселей и в `newspaper`, и в `layout`; анализ структуры можно
сочетать с существующими newspaper-параметрами.

Газетные колонки определяются прежним рекурсивным поиском gutter с поддержкой текста
с обеих сторон. Вместо жёстких вертикальных корзин используются ближайшие строки
в пределах типичной высоты строки; это допускает небольшое смещение колонок.
Нет фиксированного числа колонок или требования одинаковой ширины. Нужны хотя бы
три независимых пары строк. Пересекающие gutter заголовки отделяют секции;
в секции читается колонка сверху вниз, затем следующая слева направо.

Таблицы используют горизонтальные/вертикальные проекции штрихов и локальную проверку
границ каждой ячейки. Короткие разрывы и достаточно длинные соосные сегменты поддерживаются.
При отсутствии внутренней границы соседние базовые ячейки образуют прямоугольный
`spanning_candidate` с `row_span`/`column_span`. Слабая граница сохраняет кандидатов
и даёт `ambiguous`; непрямоугольное объединение также требует проверки. Если есть
только горизонтальные разделители, сохраняются физические строки без вымышленных
столбцов. Внешние границы и отсутствующие строки не достраиваются по догадке.
Порядок таблицы — строка, ячейка слева направо, строки текста внутри ячейки.
Верхняя ячейка на всю ширину может иметь `heading_candidate`; это геометрическая гипотеза.

`configuration.document_structure` содержит области, границы, порядок, row/column,
spans, исходный `source_order` и связи с `fragment-NNNNNN`. В нормализованном
`OCRPageResult` те же данные доступны в необязательном `structure` (при отсутствии
не сериализуется). `page_id`/`image_id` и Result/Sample 1.0 сохранены. Координаты
native-фрагментов не заменяются рамками ячеек; агрегатные рамки — только envelope
реальных фрагментов. Ошибки провайдера сохраняют ссылку на правильный фрагмент после
перестановки. Для слов Tesseract сохраняется иерархия word → line → block.

Сопоставление выполняется только когда каждый фрагмент однозначно попадает в одну
область. Отсутствие координат, пересечение областей или расхождение текста с native
фрагментами сохраняют исходный текст/порядок и `assignment_status: "ambiguous"`.
Для line-модели рамка известна из фактически отправленного crop, даже если модель
не вернула свои координаты. При неопределённом layout crops не выдаются, line-профиль
возвращает `LayoutUnavailable`; существующий явный page-fallback остаётся доступен.

Кандидаты исторических записей опираются на физическую строку таблицы либо явный номер
на левом крае: `№ 12`, `12.`, `12)`, `Дворъ 12`, `Семья № 12`, `Хозяйство 12`.
Слова одной обнаруженной строки рассматриваются вместе, но не исправляются. Продолжения
одной области до следующего номера остаются вместе. Все записи имеют `candidate`,
а несколько номеров в одной физической строке дают `ambiguous` без назначения record_id.
Ячейки, пересекающие несколько строк, не приписываются одной записи. Неразлинованные
соседние ячейки и ненумерованный текст вне разлинованной таблицы не получают предполагаемых связей: `record_id: null`,
`record_status: "unresolved"`. Номера, ФИО, семейные связи и пропущенные сведения не создаются.

Все bbox фрагментов, областей и строк в результате адаптера возвращаются в пиксели
исходной страницы через существующий `restore_geometry`; используются floor/ceil
и ограничение границами исходного изображения. Диагностические `separator_ranges`
остаются диапазонами в явно указанной системе `layout_input`/`prepared_raster`,
с `reference_size` и при повороте `effective_to_original_affine`; они не выдаются
за native-координаты букв или точные контуры разделителей.

В standalone Python `detect_layout(image, category, settings)` анализирует переданный
растр. Для выравнивания сначала вызовите `prepare_layout_raster(image, settings)`,
затем анализируйте возвращённый растр и примените возвращённый inverse к результату OCR.
В адаптере эти действия выполняются автоматически; нельзя повторно применить inverse.

Тексты внутри native-фрагментов сохраняются дословно. Меняются их порядок и разделители
строк/областей, но не `ѣ і ѳ ѵ ъ`, регистр, пунктуация или историческое написание.
Существующий `STRICT_PROMPT` VLM уже требует буквальной транскрипции и запрещает догадки;
поисковая нормализация и извлечение генеалогических сведений не изменялись.

Проверки из корня без моделей и GPU:

```text
python -m pytest tests/unit/test_document_layout.py examples/genealogy-service/services/recognition/tests/test_layout.py --basetemp=.verification/layout-tests
python -m pytest tests/unit/test_ocr_quality.py tests/unit/test_benchmark_runner.py tests/unit/test_ocr_evaluation.py tests/ocr_benchmark/test_benchmark.py --basetemp=.verification/quality-tests
python -m ruff check .
python -m ruff format --check .
```

Новый тестовый модуль также запускает B-06.1 на искусственных before/after Result для
всех трёх типов. Они проверяют порядок и совместимость, не измеряют реальную модель.
Для реальных измерений подготовьте canonical approved-эталоны и план benchmark с двумя
`models`: одинаковые engine/weights/device, но без `adapter.layout` и с ним. При этом
сравниваются настройки на текущем коде; сравнение с предыдущей версией алгоритмов
требует отдельно сохранённых baseline-результатов той версии.

```text
python -m experiments.ocr_benchmark --mode inference --config LOCAL_LAYOUT_PLAN.json --run-id layout-real-001
python -m experiments.ocr_benchmark --mode evaluate --config LOCAL_LAYOUT_PLAN.json --input-run .verification/ocr-benchmark/layout-real-001 --run-id layout-report-001
python -m experiments.ocr_benchmark --mode evaluate --config LOCAL_LAYOUT_PLAN.json --results local-results/before --results local-results/after --run-id layout-compare-001
```

Последняя команда принимает canonical Result JSON, а не PageOutcome/DocumentOutcome.
Для raw derived-результатов benchmark используйте `--input-run` с проверками lineage.
B-06.1 исключает `document_structure`, `layout_preparation` и `order_policy` из
идентичности модели: наблюдения разных страниц не создают разные модели; настройки
`adapter.layout` продолжают различать эксперименты. CER/WER не заменяют проверки структуры.

Ограничения: плотная рукопись, сильный/локальный наклон, нелинейная деформация, бледные
разделители, иллюстрации и сложные объединения требуют проверки на реальных сканах.
Отсутствие черты может означать и объединение, и утрату изображения, поэтому spans
остаются кандидатами. Алгоритм не связывает газетные статьи между колонками/страницами
и не подтверждает, что строка таблицы — одна историческая запись. Увеличение реального
качества OCR в B-06.2 без соответствующих измерений не заявляется.

При пустой странице или ненадёжной разметке построчный профиль возвращает
`LayoutUnavailable` до вызова модели. Можно указать `fallback_model` с областью
`page` и `allow_fallback=true` для одной попытки распознавания целой страницы.
Для проверки результатов вручную смотрите причину в `configuration.line_segmentation`.

Эвристика рассчитана на читаемые промежутки и контрастные строки. Наклон, просвечивание,
штампы, тесный почерк, охватывающие несколько ячеек записи и текст на полях требуют проверки
на реальных страницах. Порядок сложных таблиц без различимой разлиновки определяется приближённо.

## Configure RapidOCR on CPU

Install the optional runtime from the repository root:

```powershell
python -m pip install "./examples/genealogy-service/services/recognition[rapidocr]"
```

Provision both files under a local weights directory. Keep the publisher's license and
applicable notices with any redistribution. Downloads are an explicit setup step.

| Local path | Artifact | SHA-256 |
| --- | --- | --- |
| `rapidocr/det.onnx` | [RapidOCR conversion of PP-OCRv6 small detector](https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/master/onnx/PP-OCRv6/det/PP-OCRv6_det_small.onnx) | `090f04abcd9d9a7498bc4ebf677e4cb9bdce1fe4197ddb7e529f1ef44e1ff94f` |
| `rapidocr/rec.onnx` | [Metrika Labs Cyrillic tiny, pinned revision](https://huggingface.co/metrika-labs/PP-OCRv6_tiny_rec_cyrillic_onnx/resolve/97605e1/inference.onnx) | `d804d23767efd82e188f591d77589d213d102a759785436c89ae6afb88721d05` |
| `tesseract/rus.traineddata` | [Tesseract Russian model, optional for RapidOCR-only use](https://github.com/tesseract-ocr/tessdata_fast/blob/4.1.0/rus.traineddata) | `e16e5e036cce1d9ec2b00063cf8b54472625b9e14d893a169e2b0dedeb4df225` |

Use `profiles/ocr-02-cpu.json` as the trusted catalog. Set the request's `model` to
`rapidocr-cyrillic-cpu` and supply the weights root to the CLI. To use it in Backend,
set `OCR_CATALOG_PATH`, `OCR_WEIGHTS_ROOT` and
`OCR_PROFILE=rapidocr-cyrillic-cpu` for the Worker and install the extra
in the interpreter selected by `OCR_PYTHON`. The supplied catalog pins the hashes of the two ONNX files.
The Tesseract profile resolves its executable from PATH.

For one technical fallback in a Python or CLI page request, set
`model="print-cpu-pilot"`, `fallback_model="rapidocr-cyrillic-cpu"` and
`allow_fallback=true`. Inspect `attempts` in the original JSON for the failure and
the fallback trigger. Backend currently selects the primary profile from configuration.

The opt-in CPU integration test uses the existing newspaper fixture. Set
`GENEALOGY_OCR_CPU_WEIGHTS` to the prepared weights root and `GENEALOGY_OCR_TESSERACT`
to the Tesseract executable, then run:

```powershell
python -m pytest tests/unit/test_ocr_providers.py -q
```

See [OCR-02 report](OCR-02-report.md) for comparison, licenses and verification.

## Historical newspaper profile

Use `profiles/ocr-04-newspaper.json` as the trusted catalog. Select
`newspaper-print` for the existing `tesseract/rus.traineddata` model or
`newspaper-prereform` for the [Iskra OCR model](https://github.com/AButon-8/iskra_ocr).
The latter expects `iskra/orus.traineddata` under the weights root and pins the
model inventory. The tested [model file](https://raw.githubusercontent.com/AButon-8/iskra_ocr/84abdbf5aca14a5665eaa8627556ef1e77621616/orus.traineddata)
has SHA-256 `cac59e7e4b8e29de87a1ab8c831c8abff5bfc4492f137adc3bd31ec9e8bf2a13`.
Retain the author's attribution and Apache-2.0 license if redistributing it.

Set `model` in the page request, or `OCR_PROFILE` in Backend, to the chosen profile.
For newspaper pages, Tesseract PSM 3 and RapidOCR look for gutters in their
detected text geometry. They read each column top to bottom, left to right,
and emit spanning text separately. Disjoint regions are recognized with the
same engine. When a crop fails or misses text geometry from the whole-page
pass, that region retains its whole-page fragments in the inferred order.
Use PSM 4 for a known single-column Tesseract input.
A dedicated profile for a degraded scan can set
`newspaper.enhance_contrast` to true and `newspaper.deskew_degrees` to a measured
correction angle (positive counterclockwise). Both are opt-in and the reported
boxes use the original image's pixels.

Run the CLI with `--normalized` to export linked blocks, lines and words with
original-image coordinates. The `heading_candidate` role marks a typographic
hint or text spanning an inferred gutter. See [OCR-04 report](OCR-04-report.md)
for the original Tesseract benchmark.

## Engines and source safety

- Tesseract rus: CPU; explicit executable/psm; native TXT/TSV and confidence.
- RapidOCR: local PP-OCRv6 detector and Cyrillic ONNX recognizer on CPU.
- PaddleOCR: local v5 mobile detector + Cyrillic recognizer; explicit CPU/CUDA.
- EasyOCR: local CRAFT/cyrillic_g2, downloads disabled.
- TrOCR RU: experimental; registered single-line input only, no page segmentation implemented.
- Qwen3-VL-2B: experimental; local safetensors, strict transcription protocol, pixel/token limits.

JPEG/PNG/single-frame TIFF are checked by actual SHA-256 and dimensions. Adapters expect RGB/L/1;
RGBA, palette, CMYK and unusual TIFF modes require an explicit recorded derivative/preparation step.
Original files are read only. The adapter's temporary RGB PNG does not replace the original;
effective_input_sha256 records it. No EXIF transpose or ICC conversion is implicit.
Runtime guardrails reject source files above 512 MiB / 80 million declared pixels before reading;
a smaller limit should be enforced by the caller as in A-01.3. Pillow validates decoded dimensions.
User-supplied relative paths reject traversal, symlinks/junctions and drive-qualified paths.

Results retain text, regions, native observations, model IDs/version hashes, parameters, timing,
status and errors. No fabricated text, confidence or boxes are emitted on failure. Success is an
execution status; quality_status remains NOT_ASSESSED without an independent quality assessment.
A document is completed only if all page outcomes complete, failed if all fail, otherwise partial.
Technical fallback is explicit, at most once; partial or low confidence does not trigger it.

## Experiments and Backend boundary

Old imports under experiments/ocr_adapters and experiments/recognition_interface are compatibility
facades. tests/ocr_benchmark reexports the same model objects; benchmark scoring, reference review,
image preparation and runner remain research tools with their own optional dependencies.

Backend integration A-01.5 must still implement: source ownership, async/process supervision and
cancellation, persistent artifact publication, fencing, idempotency, per-page/job-attempt mapping,
safe public diagnostics and a timeout budget for all pages/fallbacks. Synchronous methods here
must not block the API/Worker heartbeat loop. Model attempts are not PostgreSQL job attempts.
This store is an optional local OCR result store, not a second system of original document storage.
No queue, Worker, PostgreSQL, authorization or C algorithm is added by this package.

See root B-01-B-02-report.md and docs/ocr/b02/evidence.json for actual verification and limitations.

## Verified real execution

Tesseract v5.5.3.20260724 with rus from tessdata_fast 4.1.0 was actually invoked through an
installed wheel in a clean venv on all five existing newspaper JPEGs. All five calls completed;
source hashes stayed unchanged. Raw results and request/config files are under docs/ocr/b02/real
and docs/ocr/b02/requests. This validates the Tesseract binding, not its accuracy or other engines.
Official real CER/WER remains NOT_EVALUATED: no canonical verified real references are available.
Metric books, revision lists and handwritten historical inputs still need real datasets and tests.
The locally extracted runtime and 3.9 MB Russian weights stay in ignored .verification; none are
bundled with this package. Large model weights were not downloaded.

## Metric books

Use `profiles/ocr-05-metric.json` with `metric-book-cpu` for historical Russian metrical
books. See [OCR-05](OCR-05-report.md) for the local CPU setup, pinned model files,
pilot transcriptions and evaluation workflow.

## Revision lists

Use `profiles/ocr-06-revision.json` with `revision-list-cpu` for historical Russian
revision lists. See [OCR-06](OCR-06-report.md) for configuration, sample results,
manual corrections and the table layout probe.

For the opt-in Backend CPU image, offline container smoke check and Central profile switch/rollback, see [Health and RapidOCR operator guide](../../infra/health-rapidocr.md). The built-in adapter verifies a pinned model inventory before inference.
