# Воспроизводимый сценарий OCR/HTR benchmark

Реализация и полная инструкция: [experiments/ocr_benchmark/README.md](../../experiments/ocr_benchmark/README.md).

После установки лёгких зависимостей из `experiments/ocr_benchmark/requirements.txt` одна команда выполняет manifest → подготовку независимых вариантов → синтетический stub → approved-only оценку → отчёты JSON/CSV/Markdown:

```text
python -m experiments.ocr_benchmark --mode smoke --config experiments/ocr_benchmark/smoke.json
```

Режим inference запускает выбранные локальные адаптеры и оценку; evaluate пересчитывает метрики сохранённого запуска без моделей. Веса и тяжёлые runtime устанавливаются отдельно. Сценарий не меняет production API или очередь и не превращает legacy manifest в утверждённые эталоны.

Smoke использует только маленький явно синтетический PNG и заранее заданный stub-ответ. Его числа проверяют инфраструктуру; результаты реального OCR/HTR на газетах, метрических книгах и ревизских сказках здесь не заявляются. Отсутствующие классы и неутверждённые эталоны получают NOT_EVALUATED.


Проверено в текущем checkout: **269 тестов прошли**, включая 16 тестов полного сценария на синтетике. После уточнения побайтового snapshot входных метаданных эти 16 тестов повторно прошли. Ruff check/format и git diff --check прошли. Реальные CLI-запуски smoke-final-001 и evaluate-final-001 завершились success в `.verification/ocr-benchmark/`; в них использован только synthetic-stub, тяжёлые модели не запускались и веса не скачивались. CI workflow проверен как YAML; его удалённый запуск здесь не выполнялся.
