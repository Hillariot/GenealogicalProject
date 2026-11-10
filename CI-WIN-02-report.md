# CI-WIN-02 — детерминированное тестирование time_budget C-02

Дата: 10 ноября 2026. Checkout: `C:/Users/Home/Documents/GitHub/GenealogicalProject-C`; ветка `devbridge/C/C-02`; исходный HEAD `0665e91db4f7250f937ed376f42543441d3e1a76`. До начала изменений рабочее дерево было чистым.

## Первопричина

Дефект находится в предположении теста, что операция обязательно займёт больше 1e-12 секунды по используемым часам. Production-источник времени уже монотонный: `from time import monotonic` в relationships/inference.py. `_Run` вычисляет `deadline = started + config.time_budget_seconds`, а `expired()` сравнивает `monotonic() >= deadline` и добавляет причину time_budget.

На локальном Windows/Python 3.12.14 `time.get_clock_info("monotonic")` сообщает GetTickCount64(), monotonic=True, adjustable=False, resolution=0.015625 секунды. Несколько checkpoint могут видеть одно и то же время, пока реальная работа уже выполняется. На Python/ОС с более точными часами тот же тест обычно успевает увидеть изменение времени.

Дополнительно результат сложения зависит от абсолютного uptime:

- started=1024.0: ULP=2.2737367544323206e-13; прибавление 1e-12 даёт deadline-started=9.094947017729282e-13. Если следующий отсчёт остался 1024, бюджет ещё не истёк.
- started=1e9: ULP=1.1920928955078125e-07; 1e-12 теряется, deadline==started. Даже неизменившийся отсчёт удовлетворяет >= и помечает исчерпание бюджета.

Это подтверждено на исходном тесте подменой только monotonic: замороженное значение 1024 — FAIL/truncated=False; 1e9 — PASS/truncated=True. Следовательно, исход зависел и от разрешения часов, и от uptime/округления, а не от доказанного превышения бюджета.

## Контрольные точки и раннее завершение

Изучены inference.py и inference_models.py целиком в части бюджетов:

1. Время начала считывается до валидации входа; эти операции входят в бюджет.
2. Проверка expired выполняется перед принятием очередного direct evidence.
3. Отдельная проверка выполняется перед indirect phase, даже если direct evidence нет.
4. Внутри _indirect есть проверки на очередном факте, подтверждённой связи и паре детей общего родителя; возможен ранний return из генератора.
5. Есть проверка перед scoring каждого кандидата.
6. Другие остановки: max_participants/max_context_bytes пропускают генерацию; max_evidence/max_hypotheses прекращают набор или обрезают кандидатов. Причины сохраняются раздельно.
7. Финальный InferenceResult формируется в одном месте: truncated=bool(run.reasons), причины отсортированы. Модель проверяет согласованность флага и причин.

Ограничение кооперативное, что явно указано в docstring и limitations результата. Парсер/валидация/один scoring step не прерываются посередине. После последнего кандидата новой проверки времени нет: полный расчёт может завершиться, не встретив следующий checkpoint. Само по себе это не доказывает усечение результата. В исходном сценарии checkpoint существуют, но все могут видеть один отсчёт Windows-часов; отсутствие проверки не является причиной выявленного сбоя.

## Минимальное исправление

Production-код не менялся: существующий модульный monotonic уже позволяет локальную подмену через pytest monkeypatch. Переход на наносекунды или изменение публичной конфигурации не нужны для исправления ошибочного тестового предположения.

Изменённые файлы:

- `examples/genealogy-service/services/genealogy/tests/test_relationship_inference.py`: для time_budget используются часы с первым отсчётом 1024 и последующими 1025, бюджет равен одной модельной секунде. Для других четырёх бюджетов часы заморожены на 1024 и не мешают проверке соответствующего ресурса. Это изменение единиц тестового сценария с управляемым достижением deadline, а не повышение рабочего лимита ради CI.
- Там же добавлены границы elapsed=0, 0.5, 1, 2 при бюджете 1; до deadline проверяется полный результат без truncated, на deadline и после — truncated с единственной причиной time_budget. Добавлены истечение после первого scoring из двух кандидатов (два evidence, одна proposal) и пустой direct phase с проверкой перед indirect phase.
- `examples/genealogy-service/apps/api/tests/test_relationships.py`: настоящий API inference с управляемыми часами достигает deadline; ожидается 422 и отсутствие RelationRun, RelationProposal, RelationRevision в БД. Усечённый результат не сохраняется как полный. Проверка прошла на SQLite и disposable PostgreSQL.
- `CI-WIN-02-report.md`: этот отчёт.

Тесты не используют sleep, реальную загрузку CPU, платформенные skip/xfail или фиксированное число операций, которые «должны успеть» за заданный срок. Новый сценарий partial scoring двигает часы в семантической точке первого scoring, а не после случайного количества системных ticks.

## Проверки и чувствительность теста

Проблемный node сохранён: `test_budgets_are_explicit[config4-time_budget]`.

| Проверка | Результат |
| --- | --- |
| Проблемный node, 50 отдельных процессов pytest | 50/50 PASS |
| Весь test_relationship_inference.py | 91 passed |
| Полная genealogy regression | 329 passed |
| Новый API budget-тест, SQLite и PostgreSQL | 2 passed |
| Backend portable regression | 175 passed, 168 skipped, 0 failed |
| Ruff check | PASS |
| Ruff format --check | PASS |
| git diff --check | PASS |

Мутационная проверка выполнена в отдельном процессе: перед pytest временно подменён `inference._Run.expired = lambda self: False`, без изменения файлов реализации. Выборка inference-тестов `-k time_budget` дала **4 failed, 2 passed, 85 deselected**. Падают исходный проблемный node, граничные elapsed=1/2 и сценарий partial scoring. Значит, тесты выявляют реально отключённую проверку deadline, а не устанавливают truncated сами. После завершения процесса штатная реализация неизменна; все регрессии выполнялись с ней.

Команды (из checkout, Python `.verification/venv/Scripts/python.exe`):

```text
python -m pytest -q "examples/genealogy-service/services/genealogy/tests/test_relationship_inference.py::test_budgets_are_explicit[config4-time_budget]"
python -m pytest -q examples/genealogy-service/services/genealogy/tests/test_relationship_inference.py
python -m pytest -q examples/genealogy-service/services/genealogy/tests
python -m pytest -q examples/genealogy-service/apps/api/tests
python -m ruff check .
python -m ruff format --check .
git diff --check
```

Использованы PYTHONUTF8=1 и PYTHONPATH со src DevBridge, API, genealogy, extraction, recognition. Для portable удалены GENEALOGY_TEST_POSTGRES_URL, GENEALOGY_TEST_REDIS_URL и GENEALOGY_TEST_REDIS_EMULATOR из окружения дочернего процесса: SQLite и in-memory FakeRedis, без внешних сервисов. Для отдельного API PostgreSQL-варианта использовалась существующая явно настроенная loopback *_test БД с изолированной схемой и валидацией URL в fixture; production PostgreSQL/Redis не использовались.

JUnit-результаты сохранены локально: `.verification/ci-win-02-inference.xml`, `ci-win-02-genealogy.xml`, `ci-win-02-api-budget.xml`, `ci-win-02-portable.xml`. Ruff запускался с --no-cache. Дополнительный --junitxml сохраняет результаты и не меняет проверяемое поведение.

## Влияние и повтор Actions

Веса, алгоритм определения родства, реальные лимиты, C-01/C-02 модели, публичные контракты, production и trusted devbridge.yaml не изменены. Проверки max_participants, max_hypotheses, max_evidence, max_context_bytes сохранены и проходят с независящими от CPU часами. Риск ограничен тестовыми изменениями; прямое изменение внутреннего имени monotonic в будущем потребует обновления monkeypatch.

Windows-проверки выполнены реально. Новый тест не содержит ветвления по ОС и использует одинаковые заданные отсчёты на Windows/Linux; Ubuntu локально не запускалась из-за отсутствия рабочей Linux/WSL среды. Нужен повтор GitHub Actions на Windows и Ubuntu/Python 3.12 для подтверждения всей матрицы.

AGENTS.md прочитаны, контекст текущей C-02 сгенерирован. Поскольку CI-WIN-02 не зарегистрирована в DevBridge, отдельный локальный snapshot с этим ID создан через штатный WorkspaceManager без замены прежних checkpoint. .devbridge/.verification игнорируются Git. Commit, push и merge не выполнялись.
