# Автоматическая оценка OCR/HTR по утверждённым эталонам

Изолированный модуль экспериментов: читает существующие [Sample/Result v1.0](../../tests/ocr_benchmark/benchmark.py), проверяет целостность исходника/человеческого свидетельства и рассчитывает CER/WER через **JiWER 4.x / RapidFuzz**. Алгоритм Левенштейна не реализован самостоятельно. Production API, очередь и прежние схемы не меняются. Оценщик работает с сохранёнными результатами. Команда сбора через GPU Gateway описана ниже.

См. [OCR-08](OCR-08-report.md) для трёх исторических выборок, шаблонов ручной
транскрипции и воспроизводимой подготовки. `--document-type` задаёт категорию
и её знаменатель. `operational` в JSON и колонки в CSV показывают статусы
страниц, сохранение, проверку исходников и структуру независимо от статуса
эталона. `paired_comparisons` содержит оценки по общим утверждённым единицам.

## Оценка трёх моделей GPU Gateway

Используйте канонический каталог `samples/<тип>/<image_id>.json` с оригиналами.
Только реальные страницы с `transcript.status=approved`, действующим утверждением
и проверяемой контрольной суммой допускаются к GPU-прогону. Утверждение области
само по себе не утверждает текст всей страницы. Команда без `--run-gpu` проверяет
состав корпуса локально и показывает число допустимых страниц по типам.

```text
python -m experiments.ocr_evaluation.gpu_trial --benchmark-root /data/ocr-corpus
```

В репозитории пока нет подтверждённых реальных эталонов целых страниц в каноническом
формате для газет, метрических книг и ревизских сказок. Старые метки `approved` в газетном
манифесте сами по себе не содержат проверяемого утверждения `Sample`. Синтетические
утверждения пригодны для тестов расчётов. [Формат и порядок утверждения](../../tests/ocr_benchmark/README.md)

Для разрешённого испытания запустите команду из корня checkout с установленными DevBridge,
`genealogy-ocr`, `genealogy-api` того же коммита и лёгкими зависимостями оценщика.
На GPU-хосте задайте `OCR_NODE_URL=http://127.0.0.1:8100`, если Gateway доступен по
этому локальному адресу, и передайте `OCR_NODE_TOKEN` через защищённое окружение.

```text
python -m experiments.ocr_evaluation.gpu_trial --benchmark-root /data/ocr-corpus --output /data/ocr-trials/run-001 --run-gpu --engine manuscript --engine crnn --engine kansallis --timeout 180
```

Инструмент использует адаптер Backend OCR-03. Manuscript получает целую страницу,
CRNN и Kansallisarkisto получают строки OCR-02. Результаты сохраняются после каждого
прохода в `runs/<engine>/<image_id>.json`. В `trial.json` закреплены SHA-256 исходников,
эталонов, записей `Sample` и кода сбора. GPU Gateway может вернуть `gpu-node-unversioned`.
В этом случае для повторения инференса оператору нужен отдельный учёт версии весов на сервере.

В каталоге `evaluation/` доступны `report.json` и CSV `aggregates.csv`, `units.csv`,
`executions.csv`. Попарные оценки используют общие утверждённые страницы и группируются
по типу документа. Дипломатический CER учитывает орфографию, регистр, знаки и переносы.
WER разбивает текст по пробельным символам. Ошибки и частичные проходы учитываются
в покрытии и в `gpu_trial_operations` вместе со временем на страницу и модель,
включая подготовку и транспорт. CER и WER для таких проходов остаются пустыми.

Чтобы повторить расчёт с теми же файлами без GPU, используйте тот же корпус и каталоги
результатов в прежнем порядке. Укажите тот же `--document-type`, если сбор был ограничен типом.

```text
python -m experiments.ocr_evaluation.cli --benchmark-root /data/ocr-corpus --results /data/ocr-trials/run-001/runs/manuscript --results /data/ocr-trials/run-001/runs/crnn --results /data/ocr-trials/run-001/runs/kansallis --approved-pages-only --no-soft --output /data/ocr-trials/replay-001
```

## Установка и CLI

Из корня checkout, в экспериментальном venv с установленным DevBridge:

```text
python -m pip install -e .
python -m pip install -r experiments/ocr_evaluation/requirements.txt
python -m experiments.ocr_evaluation.cli --help
```

Реальные зарегистрированные страницы и результаты адаптеров:

```text
python -m experiments.ocr_evaluation.cli --benchmark-root tests/ocr_benchmark --results tests/ocr_benchmark/runs/local-tesseract-001 --config experiments/ocr_evaluation/configs/page.json --output .verification/quality-tesseract-001
```

--results принимает один канонический Result JSON или каталог **непосредственно с Result JSON-файлами**; параметр можно повторять для разных запусков. --output должен быть новым каталогом: предыдущий отчёт не перезаписывается. Никаких поисков по чужим манифестам или автоматического утверждения транскрипций.

В текущем benchmark газетные файлы/старый manifest.json не заменяют регистрацию в samples/CATEGORY/*.json: только канонические образцы с валидными review/checksum являются входами. [Регистрация эталонов](../../tests/ocr_benchmark/README.md), [адаптеры](../ocr_adapters/README.md). Статусы missing_reference/draft/reviewed никогда не допускаются к вычислению качества. Для page проверяется transcript страницы, для regions — transcript каждой области независимо.

Самопроверка **на синтетической фикстуре**, не измерение модели:

```text
python -m experiments.ocr_evaluation.cli --benchmark-root tests/ocr_benchmark --results tests/ocr_benchmark/runs/synthetic-fixtures/newspaper-success.json --include-synthetic --output .verification/quality-synthetic-page-001
python -m experiments.ocr_evaluation.cli --benchmark-root tests/ocr_benchmark --results tests/ocr_benchmark/runs/synthetic-fixtures/newspaper-success.json --config experiments/ocr_evaluation/configs/regions.synthetic.json --output .verification/quality-synthetic-regions-001
```

В примере выбран **один** файл success. Каталог synthetic-fixtures содержит также иллюстративные partial/failed для того же image_id; весь каталог является примером форматов, а не независимым benchmark-run. Дубликаты одной модели/страницы в одном run приводят к DUPLICATE_RESULT и исключаются из оценки, а не усредняются или выбираются по лучшему результату.

По умолчанию synthetic=true исключается. --include-synthetic добавляет отдельные synthetic-группы; real/synthetic никогда не объединяются в один CER/WER. Корневой отчёт не усредняет разные модели. Если сравнимых approved-единиц нет, status=NOT_EVALUATED, metrics=null (или нет групп); CSV-метрики пустые, не нули.

Коды CLI: 0 — корректный отчёт сформирован, включая законный NOT_EVALUATED; 1 — отчёт сформирован с input_errors (повреждённые/чужие результаты); 2 — некорректная конфигурация, недоступный набор или существующий output. Failed/partial OCR — данные отчёта, не подмена эталона и не ошибка самого вычислителя.

## Python API

```python
from pathlib import Path
from experiments.ocr_evaluation.evaluate import EvaluationConfig, evaluate_dataset, export_report

report = evaluate_dataset(
    Path("tests/ocr_benchmark"),
    [Path("tests/ocr_benchmark/runs/local-tesseract-001")],
    EvaluationConfig(track="page"),
)
export_report(report, Path(".verification/quality-new-run"))
```

score_text(reference, hypothesis) — низкоуровневая функция JiWER для тестов/уже допущенных строк. Контроль approved и checksum выполняют compare/evaluate_dataset; не обходить этот допуск прямыми вызовами score_text при формировании benchmark-отчётов.

## Два режима текстовой оценки

**diplomatic:** CER сравнивает точные Unicode code points, включая регистр, дореформенные буквы, знаки, начальные/конечные пробелы, табуляцию и переводы строк. Дефолтный JiWER CER удаляет краевые пробелы, поэтому передаётся явный ReduceToListOfListOfChars без Strip. Никакой автоматической NFC/NFKC или модернизации нет.

WER разбивает текст по последовательностям **Unicode whitespace**, отбрасывая пустые токены, и сравнивает полученные слова с сохранением регистра/пунктуации/букв. Это явно зафиксированная токенизация, а не полиграфическое определение русского слова. Количество пробелов и тип перевода строки сами по себе не могут оцениваться WER; для этого нужен строгий CER. Знак препинания внутри токена не удаляется.

**soft:** одинаковая явно записанная функция применяется к approved original_text и recognized_text **только в памяти**, затем вызывается тот же JiWER. Нормализованный текст из Sample не подставляется молча: его политика может отличаться от политики эксперимента.

| Правило | По умолчанию | Отключение |
|---|---|---|
| unicode_nfc | Канонически эквивалентные последовательности → NFC; не NFKC | false |
| line_endings | CRLF/CR → LF | false |
| collapse_whitespace | Последовательность Unicode whitespace → один U+0020 | false |
| strip_edges | Удаление краевых Unicode whitespace | false |

Никаких замен ѣ/е, і/и, ѳ/ф, ѵ/и, ё/е, удаления конечного ъ, смены регистра, удаления пунктуации, объединения переносов с дефисом, раскрытия сокращений или догадок по контексту. Таким образом, замена ѣ на е остаётся ошибкой в обоих режимах. NFC может считать эквивалентными составную и разложенную запись одного символа; strict code-point CER сохраняется отдельно.

Правила отключаются независимо в JSON config.normalization. configs/no-normalization.json отключает все четыре правила: результаты strict/soft совпадут. --no-soft отключает всю вторую оценку (soft=null). При collapse_whitespace=true отдельное line_endings=false не сохраняет различие CR/LF: последующее свёртывание всё равно действует; чтобы проверять различие, отключить и collapse_whitespace. Исходники/эталоны/вывод модели не записываются заново.

## CER/WER, знаменатели и агрегаты

Для каждой единицы/режима хранятся substitutions (S), deletions (D), insertions (I), reference_length (N), errors=S+D+I и rate. CER: символы, WER: токены. **rate=(S+D+I)/N**, а совокупный rate — **sum(errors)/sum(reference_length)**, не среднее процентов страниц. Совпадения/редактирование вычисляет JiWER/RapidFuzz; агрегирование только суммирует готовые счётчики. 0.1 означает 10%; значение может превышать 1 (100%) при множестве вставок. «Точность=1-CER» не вычисляется.

Пример: на странице N=9 получено 9 ошибок, на странице N=1 ошибок нет. Совокупный CER=9/10=0.9, а не (1+0)/2=0.5. Страницы и области оцениваются отдельными track: нельзя сложить страницу и её строки как независимые наблюдения.

Пустой **approved** эталон — допустимая проверенная пустая область, а не missing_reference. JiWER 4 умеет считать вставки для пустой строки. Однако в этом отчёте при N=0 rate=null со статусом UNDEFINED_EMPTY_REFERENCE, чтобы не выдавать число вставок за нормированный процент. Вставки из таких единиц входят в общий числитель; если суммарный N>0, общий rate определён. Если весь корпус пуст, процент не определён даже при нуле ошибок; сами счётчики остаются доступны. Это отличается от специальной конвенции JiWER для empty-reference rate и записано намеренно.

## Области, соответствие и порядок чтения

Для --track regions по умолчанию нужны одинаковые region_id, bbox и reading_order у reference/prediction. **Не выполняются** ближайший поиск, IoU-сопоставление, сортировка «похожих строк» или алгоритм назначения. Само равенство текстов не устанавливает связь.

Если предсказание имеет другое имя, можно явно задать config.region_matches:

```json
{
  "track": "regions",
  "region_matches": [
    {"image_id": "newspaper_01", "reference_region_id": "column-left", "prediction_region_id": "fragment-000003"}
  ]
}
```

Даже явное переименование **не отменяет** проверку точного bbox и reading_order. Дробные/расширенные detector boxes из адаптера не равны ручному bbox: будет REGION_BOUNDARIES_DIFFER и metrics=null. Для строгого сравнения одинаковых кропов нужно заранее сформировать результат в системе исходной страницы с соответствующими рамкой/порядком; данный модуль не переносит координаты из произвольных производных картинок автоматически. Если это невозможно, использовать page track и отдельно анализировать layout.

Отсутствующая область, иной порядок, неоднозначное many-to-one сопоставление, неизвестное имя эталона отмечаются в reasons/limitations и pages.alignment. Лишние prediction regions перечисляются как unmatched_predictions: их текст не превращается в выдуманный пустой эталон; сравнение помечается неполным. На page track допустимо считать raw page CER/WER без привязки строк, но несовпадающий известный layout явно помечается PAGE_SCORE_DOES_NOT_VALIDATE_REGION_LAYOUT. Это текстовая end-to-end оценка страницы, а не доказательство корректной структуры.

## Отказы и покрытие выборки

success сравнивается только с approved-эталоном. failed/partial по умолчанию не имеют количественной оценки: их текст не заменяется на "", не считается правильным, не исчезает из отчёта. approved_units, units_evaluated, approved_units_not_evaluated, not_evaluated_reasons и comparison_complete показывают покрытие. Отсутствующие страницы модели получают MISSING_RESULT. Одни «красивые» CER без покрытия нельзя использовать для ранжирования моделей.

Статус EVALUATED означает наличие хотя бы одной сравнимой единицы; comparison_complete=false предупреждает о неполном/ограниченном сравнении. Это не порог качества и не автоматическое одобрение модели. NOT_EVALUATED — законный исход без сравнимых утверждённых единиц (включая отказы), не нулевой CER.

Одинаковые engine/model_id/model_version, конфигурация, engine_version, устройство и cohort группируются внутри одного переданного run. Параметры, влияющие на алгоритм, входят в configuration_sha256; наблюдения, stderr, input checksum конкретной страницы и ресурсы из grouping-конфига исключены. Разные model/engine versions, конфигурации, устройства, run или cohorts не смешиваются. engine_version=unavailable — отдельная неизвестная версия, она не приписывается автоматически соседней успешной модели; execution records сохраняются в любом случае.

## JSON/CSV и воспроизводимость

Выход:

- report.json — настройки/хеш политики, версии JiWER/RapidFuzz, хеш реализации, исходных sample/result JSON, модели, страницы, категории документов, unit metrics и входные ошибки.
- units.csv — модель/страница/область, reference status, reasons/limitations, strict/soft S/D/I/N/error/rate; невычисленные значения пусты.
- aggregates.csv — для каждой модели __all__ и newspaper/metric_book/revision_list; те же суммы и покрытие.
- executions.csv — отдельная запись на входной Result с исходным статусом, runtime, ресурсами, ошибками и версиями framework. Время не дублируется по числу областей.

Сумма runtime_seconds_total — сумма заявленных runtime.seconds входных Result-файлов группы, включая отказы. includes_model_loading сохраняется: нельзя напрямую сравнивать cold/warm запуски. Дубликаты файлов помечены и не дают метрик качества; их execution ledger не доказывает независимость измерений времени.

Если Result.configuration.resources содержит измерения, они сохраняются как есть. Для peak_rss_bytes/peak_vram_bytes берётся максимум доступных неотрицательных конечных чисел; cpu_seconds суммируется. measured_results указывает количество измерений. При отсутствии данных value=null, а не 0; новые измерения модуль не выдумывает и profiler не запускает. Неизвестные ключи сохраняются в execution record, единицы не угадываются. NaN/Infinity в Result JSON отклоняются как input error, а не экспортируются в невалидный JSON.

Схемы Sample/Result прежние; это новый **отчёт оценки**, не параллельный формат OCR-результата. Проверяются утверждённый checksum, actual image hash, ID/геометрия результата. Локальная запись HumanReview не является аутентификацией проверяющего. При повреждении эталона/исходника оценка останавливается до расчёта; некорректные отдельные Result сохраняются в input_errors и не получают метрик.

## Проверки и ограничения

Фактические результаты и созданные отчёты: [VERIFICATION.md](VERIFICATION.md).

```text
python -m pytest tests/unit/test_ocr_evaluation.py
python -m pytest --basetemp .verification/oe-full
python -m ruff check .
python -m ruff format --check .
```

На текущей Windows-среде для общего прогона используется свежий короткий временный путь внутри workspace: длинные пути архива старого migration-теста превышали лимит Windows в предыдущей задаче. Каталог basetemp должен быть отдельным от входных данных.

Тесты используют заранее известные подстановки/пропуски/вставки символов и слов, дореформенные буквы, пробелы, пустые эталоны, несовпадения областей, weighted aggregates, отказы/дубликаты, JSON/CSV и искусственные данные. **Реальные модели не запускались, показатели реальных газет не заявляются.** В существующем каноническом наборе есть synthetic approved-примеры; они тестируют модуль, а не качество исторического OCR. Эталоны из внешнего манифеста не принимаются автоматически без регистрации и проверки задачи 02.

Официальные источники: [JiWER](https://jitsi.github.io/jiwer/), [process_characters/process_words и счётчики](https://jitsi.github.io/jiwer/reference/process/), [стандартные transforms](https://github.com/jitsi/jiwer/blob/master/src/jiwer/transformations.py), [репозиторий и Apache-2.0](https://github.com/jitsi/jiwer). Расстояние считает проверенная RapidFuzz-реализация, вызываемая JiWER.
