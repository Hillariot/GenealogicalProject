# Команды

## Дополнения 0.2.0

| Команда | Аргументы | Назначение |
|---|---|---|
| cycle start | [--name TEXT] [--description TEXT] [--task ID ...] | Первый импорт либо следующий baseline после completed |
| cycle migrate | [--name TEXT] | Идемпотентный импорт 0.1.0 с резервными копиями |
| cycle status | — | Текущий номер, ID, baseline, задачи и статус |
| cycle add-task | TASK | Включить backlog-задачу в текущий цикл |
| cycle close | [--run-tests] | Проверить и запечатать текущий цикл |
| cycle history | — | Все циклы |
| cycle show | NUMBER | Полный манифест и результат |
| cycle verify | — | Проверка baseline, seals, цепочки, архивов и принятых задач |
| cycle recover | — | Идемпотентное продолжение prepared-операции |
| task follow-up | OLD NEW | Новая backlog-задача с origin_task_id и зависимостью от принятой OLD |

Общий синтаксис сохранён: devbridge --project PATH COMMAND. Неготовый close/непройденный verify возвращают 1, неверная операция (например повторный close) — 2. report/status/validate учитывают активный цикл; старый report доступен после completed без перезаписи архива. После включения циклов редактирование архивной задачи запрещено; используйте follow-up. [Жизненный цикл и восстановление](integration-cycles.md).

В 0.2 workspace snapshot --replace сбрасывает только текущую контрольную точку/валидность результатов: предыдущие snapshots, receipts и reviews предварительно сохраняются в evidence-history. Baseline эта опция не изменяет.

Нового участника можно зарегистрировать до назначения модулей: JSON с id, role, direction, allowed_paths и modules: []. Новые модули затем добавляются в доверенную конфигурацию с согласованным владельцем. Изменения конфигурации во время цикла интеграции также попадут в глобальный diff; добавьте devbridge.yaml в область административной задачи (shared_paths включает его обязательно), чтобы проверить их через общий протокол согласования.

Общий синтаксис: devbridge [--project PATH] COMMAND. Параметр --project/-p указывается перед подкомандой. --help доступен на каждом уровне. JSON выводится в stdout, ошибки ввода — в stderr. Exit 0: успех; 1: проверка не пройдена/интеграция ещё не готова; 2: неверный ввод, конфигурация, схема, зависимость, статус или операция.

| Команда | Аргументы/опции | Результат |
|---|---|---|
| init | [DIRECTORY] [--name TEXT] | Создать автономный проект, 3 участников, 3 задачи, 9 контрактов |
| doctor | — | Проверить Python, зависимости, конфигурацию, документы, задачи и реестр |
| members | — | Участники, роли, модули, пути и список назначенных задач |
| members register | FILE | Зарегистрировать участника из JSON/YAML; модули и владение должны соответствовать конфигурации |
| tasks | [--member ID] [--status STATUS] | Задачи с фильтрами |
| task create | --file FILE | Отдельная JSON/YAML задача, начальный статус backlog |
| task claim | TASK --member ID | Назначить участника по его направлению |
| task update | TASK STATUS | Изменить статус по разрешённому переходу |
| task sync-contracts | TASK | Обновить pins из принятого реестра в backlog/ready/blocked |
| context | TASK [--output PATH] | Полный Markdown-контекст; вывод в консоль либо файл относительно проекта |
| contracts | — | Проверить все схемы, примеры и совпадение принятых хешей |
| contracts validate | NAME FILE [--side input/output] | Проверить данные модуля |
| contracts propose | NAME | Предложить изменённый/новый контракт; сбросить старые согласования |
| contracts approve | NAME --member ID | Согласовать конкретный хеш |
| contracts accept | NAME | Принять после согласований всех участников |
| workspace prepare | — | Однократно создать локальный baseline после копирования нового проекта |
| workspace snapshot | TASK [--replace] | Снять состояние; --replace явно сбрасывает старое свидетельство изменений |
| workspace check | TASK | Проверить все виды файловых изменений; записать receipt |
| workspace approve | TASK --member ID | Согласовать изменения общих ресурсов для точного хеша diff |
| validate | [--task TASK] | Структура, обязательные файлы, pins, зависимости, изменения и конфликты |
| test | [--check NAME ...] | Запустить проверки из доверенной конфигурации |
| status | — | Сводка задач и техническая валидация |
| report | [--run-tests] | JSON+Markdown отчёт; без опции использует только свежий полный кэш тестов |

## Создание задачи

Сохраните определение за пределами наблюдаемого дерева либо в .devbridge/requests/new.json:

```json
{
  "id": "T-EXTRA",
  "title": "Проверить платформенный интерфейс",
  "description": "Доработать только тестовую заглушку, без веб-сервера.",
  "assignee": "A",
  "direction": "platform",
  "priority": 2,
  "status": "backlog",
  "dependencies": ["T-B"],
  "allowed_paths": ["apps/api"],
  "required_contracts": ["Document", "PersonMention"],
  "completion_criteria": ["Контракт входных данных проверяется"],
  "required_checks": ["stub-demo"]
}
```

```text
devbridge task create --file .devbridge/requests/new.json
devbridge task update T-EXTRA ready
```

Вторая команда будет запрещена, пока T-B не done. Приоритет: 1 (высокий) — 5 (низкий). ID: латинская буква, далее до 63 латинских букв, цифр, дефисов или подчёркиваний. Пути — относительные, без glob, '..' и выхода из корня. Версии: MAJOR.MINOR.PATCH без prerelease.

Дополнительные поля отклоняются; в частности commands/command из файла задачи не исполняются. contract_pins вычисляются менеджером, check_results при создании очищаются. Не редактируйте служебные поля задачи вручную для обхода проверки.

Состояния: backlog → ready → in_progress → review → done. Выход blocked → backlog/ready/in_progress. review → in_progress разрешает доработку; done → ready переоткрывает задачу, а done → blocked позволяет сначала обновить устаревшие контракты. Переоткрытая задача требует новой согласованной контрольной точки.

## Команды 0.3.0

Общий синтаксис: `devbridge --project PATH COMMAND`. Для git init/status/origin/diff/branches/worktrees devbridge.yaml не требуется. Для задач и интеграции требуется управляемый проект с .git в собственном корне.

| Команда | Аргументы и опции | Результат |
|---|---|---|
| git init | — | main без перезаписи существующей истории |
| git origin | URL | HTTPS origin без credentials; другой существующий origin сохраняется |
| git status | — | Ветка, SHA, автор-метаданные, изменённые пути, clean |
| git diff | BASE [--head REV] | Все изменения, включая удаления; без HEAD учитывает рабочую папку |
| git branches | [--base main] [--head HEAD] | ahead/behind, merge-base, конфликты |
| git branch | TASK --member ID [--base HEAD] | Создать devbridge/ID/TASK; переключение выполняется человеком через git switch |
| git worktree-add | TASK DEST --member ID [--base HEAD] | Новый worktree вне текущего репозитория |
| git worktrees | — | Список зарегистрированных worktrees |
| git worktree-remove | DEST | Удалить чистый вторичный worktree; при наличии .devbridge сначала требуется его резервная копия и явная очистка человеком |
| git prepare | TASK [--base HEAD] | Новый локальный baseline для backlog-задачи от точного чистого SHA; прежние receipts не импортируются |
| git ready | TASK [--base main] [--head REV] | Отчёт путей/контрактов/конфликтов, локальная готовность; exit 1 при неготовности |
| git approve | TASK --member ID [--base main] [--head REV] | Локальное согласование общих изменений для точных base/head/task/diff |
| git record-task | TASK REV [--base TASK_BASE] | Проверить уже интегрированный done-коммит и записать свежий receipt |
| cycle bind-git | REV | Привязать старый baseline к совпадающей ревизии; существующий pin не меняется |
| github status | OWNER/REPO [--network] | Локальная доступность; сведения репозитория при включённой сети и токене |
| github link-issue | TASK NUMBER OWNER/REPO [--network] | Проверить Issue и сохранить локальную связь |
| github pr | TASK OWNER/REPO [--base main] [--issue N] [--create] [--network] | Без --create: JSON draft PR. Создание требует --create --network, токен и git ready |
| github checks | OWNER/REPO SHA [--network] | Check runs и последние commit statuses |
| github reviews | OWNER/REPO NUMBER [--network] | Все страницы review |
| github permission | OWNER/REPO NUMBER SHA --check NAME --reviewer LOGIN [--network] | Консервативная готовность точного SHA; --check/--reviewer можно повторять |

Токен читается из GITHUB_TOKEN и не записывается. Без токена сетевые команды возвращают exit 2; локальные команды продолжают работать. DevBridge не предоставляет push/fetch/merge команд и не объединяет PR автоматически.
