"""Generate agent instructions from live project data, never hand-maintained copies."""

import json

from devbridge.contracts import ContractManager
from devbridge.cycles import IntegrationCycleManager
from devbridge.errors import DevBridgeError
from devbridge.project import ProjectManager
from devbridge.tasks import TaskManager
from devbridge.version_control import GitAdapter


class AgentContextManager:
    def __init__(self, project: ProjectManager):
        self.project = project

    def generate(self, task_id: str) -> str:
        manager = TaskManager(self.project)
        task = manager.get(task_id)
        manager.validate(task)
        if not task.assignee:
            raise DevBridgeError("Claim task before generating a personal context")
        member = self.project.member(task.assignee)
        contracts = ContractManager(self.project)
        issues = contracts.verify() + contracts.check_pins(task)
        if issues:
            raise DevBridgeError("; ".join(issues))
        dependency_issues = manager.dependency_issues(task)
        config = self.project.config
        cycle = IntegrationCycleManager(self.project).current()
        lines = [
            f"# {config.name}: {task.id} — {task.title}",
            "",
            config.description,
            "",
            "## Участник и задача",
            "",
            f"{member.id}: {member.role}; направление: {member.direction}.",
            f"Статус: {task.status}; приоритет: {task.priority}; изменена: {task.updated_at}.",
            "",
            task.description,
            "",
            "## Требования проекта",
            "",
        ]
        lines += [f"- {r}" for r in config.requirements]
        if cycle:
            lines += [
                "",
                "## Цикл интеграции",
                "",
                f"{cycle.number}: {cycle.name}; ID {cycle.cycle_id}; статус {cycle.status.value}.",
                f"Baseline {cycle.baseline_id}; SHA-256: {cycle.baseline_hash}.",
                f"Задача включена в цикл: {'да' if task.id in cycle.task_ids else 'нет; требуется cycle add-task'}.",
                "После cycle close начните следующий цикл. Архивные задачи изменять нельзя: используйте task follow-up.",
            ]
        git = GitAdapter.discover(self.project.root)
        if git:
            state = git.state()
            lines += [
                "",
                "## Git",
                "",
                f"Ветка: {state['branch']}; HEAD: {state['revision']}; чистое дерево: {state['clean']}.",
                f"Ветка задачи: {git.task_branch(member.id, task.id)}.",
                f"Git baseline цикла: {cycle.baseline_git_revision if cycle else 'локальный workflow задачи; интеграционный цикл у координатора'}.",
                "После смены SHA повторите проверки. Локальный receipt не подтверждает GitHub review.",
            ]
        lines += ["", "## Правила архитектуры", ""] + [f"- {r}" for r in config.architecture_rules]
        lines += ["", "## Разрешённые пути этой задачи", ""] + [
            f"- {p}/" for p in task.allowed_paths
        ]
        lines += ["", "## Модули и зависимости компонентов", ""]
        for module in config.modules:
            lines.append(
                f"- {module.id}: {module.path}/; владелец {module.owner}; зависит от {', '.join(module.dependencies) or '—'}"
            )
        lines += ["", "## Зависимости задачи", ""]
        for dependency in task.dependencies:
            dep = manager.get(dependency)
            lines.append(f"- {dep.id}: {dep.title} [{dep.status}]")
        if not task.dependencies:
            lines.append("Обязательных зависимостей нет.")
        lines += [f"- БЛОКИРОВКА: {issue}" for issue in dependency_issues]
        lines += ["", "## Актуальные контракты и закреплённые контрольные суммы", ""]
        for name in task.required_contracts:
            contract = contracts.get(name)
            pin = task.contract_pins[name]
            lines += [
                f"### {name} {pin.version}",
                "",
                f"SHA-256: {pin.sha256}",
                "",
                "```json",
                json.dumps(contract.model_dump(mode="json"), ensure_ascii=False, indent=2),
                "```",
                "",
            ]
        lines += ["## Критерии завершения", ""] + [f"- {c}" for c in task.completion_criteria]
        lines += ["", "## Разрешённые проверки", ""]
        for name in task.required_checks:
            lines.append(f"- {name}: {json.dumps(config.checks[name].argv, ensure_ascii=False)}")
        lines += [
            "",
            "## Ограничения и рабочий процесс",
            "",
            "- Не изменяйте чужие модули и файлы вне разрешённых путей задачи.",
            "- Общие ресурсы требуют согласования всех участников для точного набора изменений.",
            "- Изменение контракта: propose → approve всеми участниками → accept; затем обновите закреплённые версии задач.",
            "- Сначала task update TASK in_progress, затем workspace snapshot TASK перед изменениями.",
            "- После работы: workspace check TASK, task update TASK review, task update TASK done.",
            "- Снимок сравнивает всю общую папку и не определяет автора; согласуйте контрольную точку с коллегами.",
            "- Разные компьютеры не синхронизируются. Инструкции владения не являются защитой ОС.",
            "- Git: используйте отдельную ветку devbridge/MEMBER/TASK или worktree; не копируйте .devbridge коллег.",
            "- GitHub требует явного --network и токена окружения; локальные receipts не заменяют GitHub review. Автоматический merge запрещён.",
            "- Не подключайте сервер, платные API или реальные алгоритмы OCR/родства.",
            "",
            "## Исходная документация проекта",
            "",
        ]
        for filename, content in self.project.documentation().items():
            lines += [f"### {filename}", "", content, ""]
        return "\n".join(lines).rstrip() + "\n"
