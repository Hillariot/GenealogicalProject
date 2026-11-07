# DevBridge 0.3.0

GitAdapter поддерживает ветки `devbridge/A/T-A`, отдельные worktrees, diff от точного commit, контроль путей и конфликтов. Завершённые циклы закрепляют Git SHA; смена коммита делает результаты тестов устаревшими. GitHubAdapter готовит draft PR офлайн, а сведения Issues/PR/checks/reviews получает только с явным `--network` и токеном из окружения. Автоматического merge нет. Локальный режим 0.2.0 сохранён.

Репозиторий содержит сам DevBridge. Управляемый сервис создаётся отдельно через `devbridge init`, без реализации OCR/родства. Git-режим требует `.git` в корне управляемого проекта; вложенный пример внутри репозитория инструмента автоматически остаётся локальным.

[Руководство трёх разработчиков, GitHub и защита main](docs/github-integration.md). CI для PR в main: Windows/Ubuntu, Python 3.12, pytest, Ruff, контракты, сквозные сценарии и совместимость модулей.

Добавлены последовательные циклы интеграции: отдельные baseline, snapshots/receipts, запечатанная история, межцикловые зависимости задач и восстановление по журналу. Существующие команды и локальные данные 0.1.0 сохраняются. Подробно: [циклы интеграции и восстановление](docs/integration-cycles.md).

```text
devbridge --project my-genealogy cycle migrate
devbridge --project my-genealogy cycle status
devbridge --project my-genealogy cycle close --run-tests
devbridge --project my-genealogy cycle start --name "Итерация 2"
devbridge --project my-genealogy task follow-up T-A T-A-2
devbridge --project my-genealogy cycle add-task T-A-2
devbridge --project my-genealogy cycle history
devbridge --project my-genealogy cycle verify
```

close завершает только явно включённые и проверенные задачи. В стартовом примере сначала нужно завершить T-A/T-B/T-C обычным рабочим процессом ниже. Новый проект включает циклы первым cycle start; существующий — идемпотентным cycle migrate. Перед импортом сохраняются исходные служебные файлы; старый baseline не удаляется.

Работающий локальный адаптер для координации разработчиков и независимых ИИ-агентов. Python 3.12+, Windows/Linux. Сеть, GitHub, сервер и ключи для работы не нужны. Это не генеалогический веб-сервис: его будущие модули представлены контрактами и тестовыми заглушками.

## Установка

Из корня репозитория (PowerShell):

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
devbridge --help
```

Linux:

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
```

Установка зависимостей в чистое окружение требует пакетов из индекса либо заранее подготовленного wheelhouse. После установки все команды работают без интернета. Полностью автономная установка описана в [docs/usage.md](docs/usage.md).

## Быстрый запуск

```text
devbridge init my-genealogy
devbridge --project my-genealogy doctor
devbridge --project my-genealogy members
devbridge --project my-genealogy tasks
devbridge --project my-genealogy contracts
devbridge --project my-genealogy test
devbridge --project my-genealogy task claim T-B --member B
devbridge --project my-genealogy context T-B
```

Параметр --project всегда ставится перед командой. Внутри папки проекта он не нужен.

Готовый пример находится в examples/genealogy-service. После копирования/checkout выполните один раз:

```text
devbridge --project examples/genealogy-service workspace prepare
devbridge --project examples/genealogy-service test
```

init создаёт такой же пример и сразу готовит локальное состояние. Повторная инициализация или перезапись файлов запрещены.

## Три разработчика

| Участник | Направление | Разрешённые директории |
|---|---|---|
| A | Platform | apps/api, apps/web, infra |
| B | Recognition | services/recognition, services/extraction, integrations/openlist |
| C | Genealogy | services/genealogy, services/search |

Для каждой пары T-A/A, T-B/B, T-C/C:

```text
devbridge task claim T-A --member A
devbridge task update T-A ready
devbridge context T-A --output .devbridge/contexts/T-A.md
devbridge task update T-A in_progress
devbridge workspace snapshot T-A
```

Теперь внесите изменения только в свои разрешённые пути. Затем:

```text
devbridge workspace check T-A
devbridge task update T-A review
devbridge task update T-A done
devbridge report --run-tests
```

Отчёт готовности появится в reports/integration.json и reports/integration.md. Пока хотя бы одна задача не done, report возвращает 1; это ожидаемая неготовность, а не ошибка инструмента. При переходах в review и done запускаются требуемые доверенные проверки.

Автоматическая воспроизводимая демонстрация трёх участников:

```text
python scripts/simulate_team.py --output .verification/team-demo
```

Скрипт активирует три независимые задачи, генерирует контексты, по согласованным контрольным точкам меняет по одному файлу в трёх модулях, проверяет контракты, завершает задачи и создаёт успешный отчёт. Реального OCR, анализа родства или HTTP-сервера он не запускает.

Демонстрация трёх последовательных циклов с сохранением первого архива и зависимостями от предыдущих задач:

```text
python scripts/simulate_cycles.py --output .verification/cycles-demo
```

Она также показывает отказ при несогласованной правке общего документа и возвращает точную демонстрационную правку, не выдавая согласований за участников.

**Общая папка:** снимки сравнивают все файлы; они не определяют автора. Если коллега пишет между вашим snapshot и check, его изменения тоже попадут в ваш diff и вызовут конфликт. Согласуйте короткие окна записи/проверки. Для независимой работы используйте отдельные Git-ветки/worktrees. Git переносит коммиты; .devbridge остаётся локальным состоянием каждого рабочего дерева.

## Проверка разработки

В объединённой ветке A/B перед полным pytest установите независимый OCR runtime и лёгкие
зависимости benchmark (без движков и весов моделей):

```text
python -m pip install ./examples/genealogy-service/services/recognition ./examples/genealogy-service/services/extraction
python -m pip install -r experiments/ocr_benchmark/requirements.txt
```

OCR-пакет: [установка и интерфейсы](examples/genealogy-service/services/recognition/README.md).
Сам DevBridge не зависит от OCR-пакета; эта установка нужна для OCR-тестов объединённого репозитория.

```text
python -m pytest
python -m ruff check .
python -m ruff format --check .
```

Тесты запрещают сетевые подключения внутри процесса; проверяют зависимости, блокировку конкурентной записи, атомарность, владение и удаление файлов, согласование и дрейф контрактов, недоверенные команды, тайм-ауты и сквозной сценарий трёх участников. Для файлового сканера инструкции владения являются организационными правилами, а не защитой ОС.

## Архитектура и возможности

- Project Manager: конфигурация, участники, модули, документация, граф зависимостей.
- Agent Context Manager: единый Markdown из актуальных задач, ТЗ, правил и полных схем.
- Task Manager: отдельный JSON на задачу, назначения, статусы, зависимости, закреплённые версии и результаты проверок.
- Contract Manager: JSON Schema 2020-12, вход/выход, примеры, валидация данных, версии, SHA-256, предложения и согласование всеми участниками.
- Workspace Manager: снимки, добавления/изменения/удаления, ограничения путей задачи и участника, подтверждения общих ресурсов, выявление пересечений.
- Integration Manager: структура, требуемые файлы, контракты, зависимости, подтверждённые изменения, доверенные тестовые команды, JSON/Markdown-отчёты.
- Storage Adapter: абстрактный интерфейс; локальная реализация с атомарной заменой файлов и блокировкой мутаций. Сетевой адаптер не реализован.

Схемы: Document, DocumentPage, Source, Person, PersonMention, FactAssertion, Relationship, MatchCandidate, ProcessingJob. Неизвестные/приблизительные значения, архивные ссылки, альтернативные факты, зависимости для будущего пересчёта, несколько браков и усыновление представлены данными.

## Ограничения

- Согласования — локальные заявления ID участников, без аутентификации и подписей. Семантические критерии завершения проверяет человек.
- Совместимость схем оценивается консервативно: любое изменение правил схемы считается потенциально несовместимым и требует major-версии. Это не математическое доказательство совместимости JSON Schema.
- Схемы проверяют структуру данных, но не существование связанных ID, историческую достоверность или целостность графа. Даты исторических событий допускают текстовые значения.
- Пересекающиеся результаты разных задач одного цикла блокируются даже при одном владельце; автоматического merge/rebase нет. Следующий цикл получает новый baseline из принятого final-state предыдущего.
- Многофайловые изменения не образуют полноценную БД-транзакцию. Публикация циклов, назначение задач и миграция используют журнал для идемпотентного восстановления; после аварии выполните cycle recover и cycle verify. Резервные копии исходников и защита от подмены всего корня доверия остаются задачей команды.
- Контрольная точка не является наблюдателем записи в реальном времени; неатомарное внешнее редактирование во время сканирования требует повторной проверки.
- GitHub-адаптер включается явно; автоматического merge, OpenAPI-генератора, sandbox для тестов, OCR/HTR, генеалогического анализа и веб-сервиса нет. Доверенные тесты выполняются с правами текущего пользователя.

Подробности: [архитектура](docs/architecture.md), [все команды](docs/commands.md), [сценарии работы](docs/usage.md), [Git и GitHub](docs/github-integration.md).

Результаты запуска: [проверки](docs/test-results.md), [успешный отчёт трёх участников](docs/examples/integration-success.md), [полное дерево файлов](docs/file-tree.md).

Версия 0.2.0: [итоговый отчёт с перечнем изменений](docs/release-0.2.0.md), [три последовательных цикла](docs/examples/three-cycles-0.2.0.json), [сохранность starter при миграции](docs/examples/starter-migration-0.2.0.json).
