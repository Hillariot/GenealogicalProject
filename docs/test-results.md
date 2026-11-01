# Результаты проверки DevBridge 0.3.0

Дата: 01.11.2026, Windows, Python 3.12.0, Git 2.47.1.windows.2, локальное .venv. Linux в этой сессии не запускался; для него подготовлена матрица CI.

| Проверка | Результат |
|---|---|
| Полный pytest существующих и добавленных на тот момент сценариев | 129 passed, 0 failures/errors/skipped; 1271.42 s |
| Финальный прогон всех новых Git/GitHub/CI/e2e сценариев после последних исправлений | 45 passed, 0 failures/errors/skipped; 488.96 s |
| Дополнительная окончательная проверка точного Git SHA и двух циклов | 13 passed, 0 failures/errors/skipped; 445.33 s |
| Уникальные выполненные тесты в итоговом наборе | 134 (46 новых и все 88 прежних) |
| python -m ruff check . | Успешно |
| python -m ruff format --check . | Успешно |
| Проверка девяти контрактов исходного примера | issues: [] |
| Editable-установка 0.3.0 | --no-index --no-deps --no-build-isolation, успешно |
| Сборка и импорт wheel | Без сети; все 21 Python-файл совпадают с итоговыми исходниками; адаптеры и шаблон LF включены |
| Исходное служебное состояние | Все 20 файлов .devbridge сохранены byte-for-byte |
| Поиск секретов | Совпадений не найдено в кандидатах и исходной резервной копии; эвристическая проверка |

Команды (в активном .venv):

```text
python -m pytest -q --basetemp .verification/v03-full --junitxml .verification/v03-full-results.xml --tb=short
python -m pytest -q tests/unit/test_git_adapter.py tests/unit/test_github_adapter.py tests/integration/test_git_cycles.py tests/integration/test_ci_contracts.py tests/e2e/test_git_team.py --basetemp .verification/v03-adapters-verified --junitxml .verification/v03-adapters-verified-results.xml --tb=short -p no:cacheprovider
python -m pytest -q tests/integration/test_git_cycles.py tests/e2e/test_git_team.py --basetemp .verification/v03-revision-final --junitxml .verification/v03-revision-verified-results.xml --tb=short -p no:cacheprovider
python -m ruff check .
python -m ruff format --check .
python -m build --wheel --no-isolation
```

Полный прогон начат до последних точечных изменений. Итоговый прогон адаптеров покрывает новые сценарии; дополнительный окончательный прогон проверяет последнюю правку привязки к SHA и два последовательных Git-цикла. Результаты объединены по уникальным pytest ID. Старые тесты не удалялись и не отключались; ожидаемая версия CLI обновлена на 0.3.0.

Git проверялся настоящим CLI во временных локальных репозиториях: три независимые ветки/worktrees, удаление с защитой локальных файлов, rename/delete/untracked, чужие модули, исходная политика владения, конфликт без изменения индекса, общие checksum-согласования, подмена схемы вместе с lock, SHA циклов, устаревшие результаты после пустого коммита, миграция 0.2, запрет сброса baseline, CRLF Windows и два последовательных Git-цикла с сохранением первого seal. GitHub проверялся подставным HTTP-транспортом: отсутствие токена, draft PR, Issue, пагинация, права, CI/review для точного SHA, self-review, dismissed/changes requested, гонка HEAD, дубли имён проверок и сетевые ошибки. В тестах сетевые соединения запрещены.

Первый запуск системным python не нашёл pytest; зависимости находятся в .venv. Ограниченная Windows sandbox также отказала атомарной записи в системную временную папку. Подтверждённые прогоны выполнены локальным .venv с временными каталогами в .verification и разрешённым запуском вне sandbox. Промежуточная ошибка теста пагинации исправлена и подтверждена итоговым прогоном.

GitHub Actions подготовлен для PR в main на Ubuntu/Windows с Python 3.12; сам удалённый workflow ещё не запускался. Реальный GitHub API и доступ к приватному remote в этой сессии не проверялись. Предыдущий отчёт: [0.2.0](test-results-0.2.0.md).
