# Git и GitHub — DevBridge 0.3.0

## Что подключено

GitAdapter работает локально через установленный Git CLI (для merge-tree нужен Git 2.38+). Поддержаны init, ветки, SHA/автор-метаданные, состояние файлов, diff, ahead/behind, merge-base, безопасное обнаружение конфликтов и worktrees. GitHubAdapter готовит draft PR без сети, связывает задачу с Issue и получает repository/checks/reviews при явном включении сети. Автоматического merge, fetch и push нет.

Репозиторий `https://github.com/Hillariot/GenealogicalProject.git` предназначен для текущих исходников DevBridge. Он не превращается в реализацию сервиса. Рабочий сервисный шаблон создаётся отдельно, с собственными devbridge.yaml, tasks, contracts и .git в корне. Вложенный examples/genealogy-service автоматически остаётся локальным примером, даже когда сам DevBridge находится в Git.

Первая отправка текущего репозитория выполняется только после отдельного подтверждения пользователя. Настройка origin не выполняет сетевого запроса, не проверяет доступность и не означает публикацию. Не используйте push --force. Если remote уже содержит историю, сначала получите её и согласуйте объединение обычными средствами Git; не заменяйте её локальной историей.

## Состав файлов и секреты

В Git включаются src, tests, scripts, docs, examples, pyproject.toml, AGENTS.md, шаблоны, схемы, lock контрактов, workflow и CODEOWNERS. .gitignore исключает .devbridge на любой глубине, виртуальные окружения, кэши, build/dist/egg-info, .verification, отчёты, журналы, временные файлы, .env и приватные ключи. .gitattributes фиксирует LF для текстов кода и конфигурации.

Перед первой публикацией проверьте список кандидатов, текстовый diff и отсутствие секретов; не добавляйте файлов с credentials даже если правило ignore отсутствует. Автоматический эвристический поиск не доказывает отсутствие всех возможных секретов. Резервная копия исходников и локальной .devbridge должна находиться вне Git-репозитория. История циклов резервируется для восстановления того же рабочего места, не используется как синхронизация компьютеров.

## Клонирование и установка инструмента

После подтверждённой первой публикации:

```text
git clone https://github.com/Hillariot/GenealogicalProject.git
cd GenealogicalProject
python -m venv .venv
```

Активируйте .venv (PowerShell: `.\.venv\Scripts\Activate.ps1`, Linux: `source .venv/bin/activate`), затем:

```text
python -m pip install -e ".[dev]"
python -m pytest
python -m ruff check .
python -m ruff format --check .
```

После установки пакетов локальные функции не требуют интернета. GitHub-токен нужен только для явных API-команд; храните его в окружении или системном менеджере секретов, не в файлах проекта. Минимальные разрешения fine-grained токена выбираются для нужного репозитория: Metadata read, Issues read, Pull requests read (write только для создания PR), Checks read, Commit statuses read. Возможность merge дополнительно определяется правами пользователя и правилами GitHub.

Для старого проекта 0.2 без .gitattributes на Windows перед созданием новых worktrees выполните в его Git-репозитории `git config core.autocrlf false`. Новые шаблоны 0.3 уже фиксируют LF в .gitattributes. Привязка SHA требует совпадения байтов; существующий baseline ради смены переводов строк не сбрасывается.

## Три участника в управляемом проекте

| ID | Направление | Пути |
|---|---|---|
| A | Platform | apps/api, apps/web, infra |
| B | Recognition | services/recognition, services/extraction, integrations/openlist |
| C | Genealogy | services/genealogy, services/search |

Общие пути: contracts, packages/models, docs/architecture, devbridge.yaml и devbridge.contracts.lock.json. Изменение должно входить в allowed_paths задачи и пройти согласование всех участников для точных base/head/task/diff. Изменение контракта дополнительно требует propose → approve → accept, увеличения версии и обновления pins. Исходная политика владения читается из базового коммита: изменение собственной конфигурации не разрешает захват чужого модуля.

Для автономной демонстрации координатор создаёт отдельный проект за пределами checkout инструмента:

```text
devbridge init ../genealogy-work
cd ../genealogy-work
devbridge git init
git add .
git commit -m "Initial managed project"
devbridge cycle start
git rev-parse HEAD
```

Последняя команда даёт согласованный BASE_SHA. Цикл и .devbridge остаются у координатора. Для одновременной работы на одной машине:

```text
devbridge git worktree-add T-A ../genealogy-A --member A --base HEAD
devbridge git worktree-add T-B ../genealogy-B --member B --base HEAD
devbridge git worktree-add T-C ../genealogy-C --member C --base HEAD
```

Каждый worktree получает ветку devbridge/A/T-A, devbridge/B/T-B или devbridge/C/T-C и собственную папку без .devbridge. Вместо worktree можно использовать `devbridge git branch T-A --member A`, затем `git switch devbridge/A/T-A`. Для разных компьютеров используйте отдельные клоны **управляемого** репозитория и ветки с тем же названием. Размещение управляемого проекта и его remote выбирается владельцем отдельно; DevBridge не создаёт удалённые репозитории.

В каждой папке участника (пример A):

```text
devbridge git prepare T-A --base HEAD
devbridge task claim T-A --member A
devbridge task update T-A ready
devbridge context T-A --output .devbridge/contexts/T-A.md
devbridge task update T-A in_progress
devbridge workspace snapshot T-A
```

git prepare создаёт новое локальное состояние только на чистом точном SHA и для backlog-задачи. Исторические done-задачи из Git допустимы, но прежние receipts не импортируются. Существующую .devbridge команда не сбрасывает. Прочитайте AGENTS.md и сгенерированный контекст до изменений. Для независимых рабочих веток не запускайте свой cycle start: интеграционный цикл ведёт координатор. Измените разрешённые файлы, затем:

```text
devbridge workspace check T-A
devbridge task update T-A review
devbridge task update T-A done
devbridge test
git add apps/api apps/web infra tasks/T-A.json
git commit -m "Complete T-A"
devbridge git ready T-A --base main
```

Смена SHA инвалидирует прежние результаты интеграционных тестов; координатор повторяет их после объединения. `git ready` даёт локальную готовность, не свидетельство аутентифицированного review. Для общих правок выполните обычный workspace approve перед done и затем git approve после commit всеми участниками; изменение SHA или diff требует повторного согласования. Для контракта включите в задачу также lock-файл. Один локальный пользователь способен указать любые ID — доверие обеспечивается GitHub.

Удаление worktree разрешено только для чистого зарегистрированного вторичного дерева. Если там есть .devbridge, сначала сделайте внешнюю резервную копию и явно очистите её вручную. DevBridge не уничтожает локальную историю автоматически.

## Issue, PR и результаты GitHub

Офлайн-подготовка:

```text
devbridge github pr T-A OWNER/REPO --issue 42
```

Команда выводит готовый JSON draft PR. После реального создания человек переводит draft в Ready for review в GitHub. Для реального управляемого репозитория после разрешённой отправки ветки и настройки GITHUB_TOKEN:

```text
devbridge github status OWNER/REPO --network
devbridge github link-issue T-A 42 OWNER/REPO --network
devbridge github pr T-A OWNER/REPO --issue 42 --create --network
devbridge github checks OWNER/REPO FULL_SHA --network
devbridge github reviews OWNER/REPO PR_NUMBER --network
devbridge github permission OWNER/REPO PR_NUMBER FULL_SHA --check "verify (windows-latest, Python 3.12)" --check "verify (ubuntu-latest, Python 3.12)" --reviewer ACTUAL_REVIEWER_LOGIN --network
```

`--check` и `--reviewer` можно повторять. Указывайте реальные обязательные проверки и GitHub-логины, не IDs A/B/C. Проверяются все страницы, точный head SHA, завершение успешных CI, последние review (dismissed/changes requested учитываются), отсутствие self-review, готовность mergeable_state и права пользователя. Неизвестное состояние, отсутствие обязательного списка или недоступность сети блокируют разрешение. Результат advisory: окончательное право объединения и ограничения задаёт GitHub, а не локальный JSON. Автоматического merge нет.

Без токена либо без --network API отключён; локальные context, contracts, workspace, Git и интеграционные циклы доступны. Токен никогда не попадает в конфигурацию, вывод состояния или сохранённую Issue-связь.

## Объединение и следующий цикл

После реальных GitHub review и зелёного CI человек объединяет ветки. Для record-task используйте merge commit с сохранением task HEAD в истории (merge --no-ff или GitHub Create a merge commit); squash/rebase меняют идентификаторы и требуют заново проверить соответствующую итоговую task-ревизию. Следите, чтобы tasks/ID.json итоговой ревизии совпадал с текущей задачей.

У координатора после каждого объединения:

```text
devbridge git record-task T-A FULL_TASK_A_SHA
devbridge git record-task T-B FULL_TASK_B_SHA
devbridge git record-task T-C FULL_TASK_C_SHA
devbridge test
devbridge report
devbridge cycle close --run-tests
devbridge cycle verify
devbridge cycle history
```

record-task принимает только уже интегрированный SHA и неизменившиеся результаты; .devbridge и старые тесты коллег не копируются. Если общие файлы менялись, координатор получает свежие локальные git approve для тех же --base/--head до record-task. GitHub review остаётся отдельным обязательным процессом доступа.

Следующий цикл начинается на точном принятом HEAD:

```text
devbridge cycle start --name "Iteration 2"
devbridge task follow-up T-A T-A-2
devbridge cycle add-task T-A-2
```

Аналогично подготовьте B/C, затем закоммитьте новые tasks и сохраните TASK_BASE_SHA до создания веток. В worktrees второй итерации используйте новые ID. При приёмке: `devbridge git record-task T-A-2 TASK_SHA --base TASK_BASE_SHA`. Такой подготовительный коммит обязан сохранять наблюдаемое дерево и lock предыдущего baseline; иначе приёмка отклоняется. Прошлые seals и задачи сохраняются.

## Рекомендуемые правила защиты main

Настройки в этом документе подготовлены, но не применены к GitHub в этой сессии.

1. Включить ruleset/branch protection для main: изменения только через PR, обязательные CI обеих платформ, запрет force push и удаления ветки, ограниченный bypass и запрет обхода администратором там, где план позволяет.
2. Require pull request reviews, dismiss stale approvals, require approval of the most recent reviewable push, require conversation resolution. Автор не засчитывается как собственный reviewer.
3. Require review from Code Owners. В текущем CODEOWNERS указан существующий @Hillariot; реальные логины/команды B и C нужно настроить до совместной работы. Защитить сам CODEOWNERS и workflow от бесконтрольного изменения.
4. CODEOWNERS с несколькими владельцами на строке требует только одного подходящего approval, а не всех. Для общих ресурсов нужно отдельное обязательное правило/check, проверяющее реальный состав участников, текущий SHA и подпись автора плюс reviews остальных. Общий порог «2 approvals» сам по себе не гарантирует согласие конкретных A/B/C. Подходящий отдельный check можно строить на GitHubAdapter с фиксированными доверенными логинами; локальные git approve не являются этим check.
5. Не хранить токены в repository variables/исходниках; использовать GitHub Secrets с минимальными правами при необходимости. Текущий CI использует contents: read, pull_request (не pull_request_target), без секретов и без автообъединения.
6. Доступность защиты приватного репозитория зависит от плана GitHub. Проверить её до первой совместной интеграции; один CODEOWNERS не даёт защиты без настроенных правил.

Официальные источники API и правил: [Pull requests](https://docs.github.com/en/rest/pulls/pulls), [Reviews](https://docs.github.com/en/rest/pulls/reviews), [Checks](https://docs.github.com/en/rest/checks/runs), [Commit statuses](https://docs.github.com/en/rest/commits/statuses), [Code owners](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/about-code-owners), [Protected branches](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/about-protected-branches).
