# CI-WIN-01 — исправление OCR_PARTIAL на Windows

Дата: 10 ноября 2026. Checkout: `C:/Users/Home/Documents/GitHub/GenealogicalProject-C`, ветка `devbridge/C/C-02`, исходный HEAD `872c807affae816c70a29bc0e67401384fae9eba`.
Указанный в окружении `.git/worktrees/GenealogicalProject-C` — служебный каталог Git. Изменения выполнены в соответствующем checkout; основной checkout GenealogicalProject не изменён.

## Точная первопричина

Pipeline передавал `Path(temp)` из TemporaryDirectory в OCR LocalStorage без канонизации. Windows TEMP может содержать короткие имена 8.3: путь указывает на правильный каталог, но `root.resolve() != root`. Проверка `genealogy_ocr.local.safe_path()` отклоняет такой корень с `ValueError("Path escapes storage root or uses a linked root")`.

Локальный traceback подтвердил путь:

```text
worker.run_delivery -> work.result -> pipeline.process
-> run_in_threadpool(prepare) -> LocalStorage.write("request.json", ...)
-> LocalStorage.path -> safe_path -> ValueError
-> worker except Exception -> service.finish(failure_code="HANDLER_PERMANENT")
```

Это происходит ДО вызова OCR transport и ДО сохранения ArtifactVersion. JobQueueService.finish сохраняет failure_code попытки и завершает processing_job с безопасным текстом ошибки. Код специального исключения не теряется: IncompleteOCR вообще не создаётся. Вторичная ошибка публикации, повторная попытка, subprocess и кодировки не являются причиной воспроизведённого дефекта.

## Почему ожидался OCR_PARTIAL

Fixture возвращает PageOutcome со статусом partial, текстом и ошибкой fixture; transport возвращает 2. Pipeline принимает этот exit code, публикует recognition artifact, затем выбрасывает IncompleteOCR("OCR_PARTIAL"). Это подкласс PermanentProcessingError с явным code; Worker сохраняет именно OCR_PARTIAL, а job становится failed для проверки человеком. Retry создаёт новую попытку и completed-версию; первая версия остаётся неизменной.

До исправления подготовка request завершалась раньше этого пути. HANDLER_PERMANENT был классификацией неожиданного ValueError, а не переклассифицированным OCR_PARTIAL.

## Изменённые файлы и способ исправления

- `examples/genealogy-service/apps/api/src/genealogy_api/pipeline.py`: `work = Path(temp).resolve()` перед созданием LocalStorage. Канонизируется созданный приложением временный каталог. Все аргументы OCR, cwd и чтение результата используют тот же work; валидация относительных путей и запреты linked paths в SDK сохранены.
- `examples/genealogy-service/apps/api/tests/test_results.py`: общая проверка partial → retry и новый тест с неканонической записью того же временного каталога через `..`. Он падает до исправления и проходит после; платформенно независим и не требует symlink-привилегий. Исходное имя теста сохранено. Дополнительно проверяются partial/completed в payload, completed job, две попытки и история кодов `[OCR_PARTIAL, None]`. Сохранены проверки количества версий, разных attempt_id и полной неизменности первой версии после retry.
- `CI-WIN-01-report.md`: этот отчёт.

Worker, OCR SDK, алгоритмы C-01/C-02, публичные контракты, devbridge.yaml и CI workflow не менялись. Нет подмены кодов ошибок, skip/xfail или ослабления истории.

## Воспроизведение

Windows, `.verification/venv/Scripts/python.exe`, Python 3.12.14, pytest 9.2.0. Использованы существующие локальные зависимости .verification/tools и .verification/backend.

```powershell
$env:PYTHONUTF8 = "1"
$env:GENEALOGY_TEST_REDIS_EMULATOR = "1"
$env:PYTHONPATH = "src;examples/genealogy-service/apps/api/src;examples/genealogy-service/services/genealogy/src;examples/genealogy-service/services/extraction/src;examples/genealogy-service/services/recognition/src"
& .verification/venv/Scripts/python.exe -m pytest -vv -s --tb=long "examples/genealogy-service/apps/api/tests/test_results.py::test_pipeline_partial_then_retry_keeps_all_versions[sqlite]"
```

До правки обычный TEMP: 4 успешных запуска с UTF8 и успешный запуск без PYTHONUTF8 (utf8_mode=0, cp1251). Гипотеза о кодировке не подтвердилась.

Настоящий 8.3 alias получен через Windows GetShortPathNameW и задан как tempfile.tempdir перед pytest. Фактический путь:

```text
C:/Users/Home/DOCUME~1/GitHub/GENEAL~2/VERIFI~1/CI-WIN~1
-> C:/Users/Home/Documents/GitHub/GenealogicalProject-C/.verification/ci-win-01-long-temporary
```

До правки с этим alias: **3/3 FAIL**, failed/HANDLER_PERMANENT с ValueError из safe_path. После правки: **3/3 PASS**, включая retry и сохранение версий. Новый переносимый тест с `..`: FAIL до правки, PASS после.

Диагностический скрипт сохранён локально в `.verification/ci-win-01-short-temp.py` (игнорируется Git). Он принимает аргументы pytest, задаёт alias и выводит исходный traceback при Processing failed. Для воспроизведения alias независимо от этого файла выполните следующий Python-код тем же интерпретатором и с окружением выше (том должен поддерживать 8.3):

```python
import ctypes, tempfile
from pathlib import Path
import pytest

root = Path(".verification/ci-win-01-long-temporary").resolve()
root.mkdir(exist_ok=True)
buffer = ctypes.create_unicode_buffer(32768)
assert ctypes.windll.kernel32.GetShortPathNameW(str(root), buffer, len(buffer))
assert Path(buffer.value) != Path(buffer.value).resolve()
tempfile.tempdir = buffer.value
raise SystemExit(
    pytest.main(
        [
            "-vv",
            "-s",
            "--tb=long",
            "examples/genealogy-service/apps/api/tests/test_results.py::test_pipeline_partial_then_retry_keeps_all_versions[sqlite]",
        ]
    )
)
```

Исходный полный GitHub Actions traceback и TEMP конкретного runner-а не получены: точное падение воспроизведено локально. Связь с окружением исходного runner-а окончательно подтвердит повтор CI.

## Проверки

Точная команда Backend portable regression в `.github/workflows/ci.yml`:

```text
python -m pytest -q examples/genealogy-service/apps/api/tests
```

Workflow использует ubuntu-latest/windows-latest, Python 3.12, установку standalone recognition/extraction/genealogy и requirements-test.lock. PYTHONUTF8, GENEALOGY_TEST_REDIS_EMULATOR и интеграционные URL в workflow не заданы.

| Проверка | Результат |
| --- | --- |
| Исходный тест отдельно + новый переносимый, SQLite | 2 passed |
| Исходный тест с настоящим коротким TEMP после правки | 3/3 passed |
| Весь test_results.py, SQLite + FakeRedis | 12 passed, 13 skipped |
| Весь test_results.py, SQLite + тестовая PostgreSQL + TCP FakeRedis | 23 passed, 2 skipped |
| Backend portable без интеграционных URL и TCP emulator | 174 passed, 167 skipped |
| Genealogy C-01/C-02 library regression | 323 passed |
| Общая DevBridge regression, python -m pytest -q | 246 passed, 3 skipped, 1 warning |
| Ruff lint | PASS |
| Ruff format --check | PASS, 266 файлов |
| git diff --check | PASS |

Повторная общая Backend regression с SQLite + disposable PostgreSQL + TCP FakeRedis: **324 passed, 17 skipped, 0 failed**, 281.82 секунды. JUnit: `.verification/ci-win-01-backend-recheck.xml`. Результат первой проверки сохранён ниже; skip в повторе соответствует штатному пропуску SQLite-варианта RQ process-теста после успешной dispatch-проверки.

Остальные команды проверки:

```text
python -m pytest -q examples/genealogy-service/apps/api/tests/test_results.py
python -m pytest -q examples/genealogy-service/services/genealogy/tests
python -m pytest -q
python -m ruff check .
python -m ruff format --check .
git diff --check
```

Для общей Backend regression задан GENEALOGY_TEST_REDIS_EMULATOR=1 и сохранён явно настроенный disposable PostgreSQL URL; для portable обе интеграционные URL и TCP emulator удалены из окружения дочернего процесса. Ruff запускался с --no-cache; DevBridge pytest — с -p no:cacheprovider для независимых кэшей.

JUnit XML сохранены в `.verification/ci-win-01-*.xml`. Дополнительные аргументы --junitxml использовались для сохранения результатов; XML вызывает предупреждения record_property в трёх acceptance-тестах.

В первом общем Backend запуске: 324 passed, 16 skipped, 1 failed. Сбой `test_killed_worker_recovery_with_tcp_transport[sqlite]`: dispatch_once вернул 0 вместо 1, до запуска handler. При отдельном повторе dispatch-проверка прошла, затем тест штатно skipped: отдельный RQ worker требует PostgreSQL. Этот путь не доходит до OCR и изменённой строки pipeline. Очередь/fixture в рамках CI-WIN-01 не менялись. Сохранены backend-all.xml и queue-recheck.xml с префиксом ci-win-01.

Общая Backend regression использует уже явно настроенную GENEALOGY_TEST_POSTGRES_URL: до подключения проверены loopback host и имя БД с окончанием `_test`, затем SELECT 1. Fixtures создают отдельные случайные схемы. Redis — явно включённый TCP FakeRedis emulator. Production PostgreSQL/Redis не использовались. Реальный OCR не запускался: отсутствие явного Tesseract root объясняет 2 skip в test_results.py.

В общей DevBridge regression 3 skip связаны с отсутствующими дополнительными зависимостями OCR benchmark/image preparation/evaluation. Единственное warning — UnicodeDecodeError в subprocess reader thread теста установленного OCR CLI. Это отдельный тест; его результат passed. Целевой OCR_PARTIAL-сценарий воспроизводился с UTF8 и не связан с этой кодировкой.

## Риски и повтор GitHub Actions

Риск для C-01/C-02 низкий: алгоритмы/контракты не затронуты, 323 библиотечных теста прошли. Изменение ограничено канонизацией временного каталога приложения. Новый тест не зависит от Windows API; настоящие 8.3 aliases дополнительно проверены на Windows. Ubuntu локально не запускалась: рабочей WSL/Linux среды нет.

Нужен повтор GitHub Actions на обеих ОС/Python 3.12 для исходного Windows runner-а и Ubuntu. Actions, commit, push, merge, rebase, cherry-pick и fetch не выполнялись; deployment/production не изменялись.

Прочитаны AGENTS.md обоих уровней. CI-WIN-01 отсутствует в реестре DevBridge: сгенерирован и прочитан контекст текущей C-02, создан отдельный локальный snapshot CI-WIN-01 через штатный WorkspaceManager с описанием пользовательской задачи. Существующий snapshot C-02 не заменялся. .devbridge и .verification остаются локальными и игнорируются Git.
