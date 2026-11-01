"""Offline, scriptable DevBridge CLI. Exit codes: 0 success, 1 failed gate, 2 invalid input."""

import json
import sys
from dataclasses import asdict
from functools import wraps
from importlib.metadata import version
from pathlib import Path
from typing import Annotated

import typer
from jsonschema.exceptions import SchemaError
from pydantic import ValidationError

from devbridge import __version__
from devbridge.agents import AgentContextManager
from devbridge.config import Member, Status, Task
from devbridge.contracts import ContractManager
from devbridge.cycles import IntegrationCycleManager
from devbridge.errors import DevBridgeError
from devbridge.integration import IntegrationManager
from devbridge.integration.git import GitIntegrationManager
from devbridge.integration.github import GitHubAdapter
from devbridge.project import ProjectManager
from devbridge.storage import LocalStorage
from devbridge.tasks import TaskManager
from devbridge.version_control import GitAdapter
from devbridge.workspace import WorkspaceManager

app = typer.Typer(
    help="DevBridge — локальная координация разработчиков и ИИ-агентов.",
    no_args_is_help=True,
    add_completion=False,
)
task_app = typer.Typer(help="Задачи, назначения, зависимости и статусы.", no_args_is_help=True)
members_app = typer.Typer(help="Участники проекта.", invoke_without_command=True)
contracts_app = typer.Typer(
    help="Контракты: проверка, предложения и согласование.", invoke_without_command=True
)
workspace_app = typer.Typer(
    help="Контрольные точки, владение и согласование общих файлов.", no_args_is_help=True
)
cycle_app = typer.Typer(
    help="Циклы интеграции: история, baseline, завершение и восстановление.", no_args_is_help=True
)
app.add_typer(task_app, name="task")
app.add_typer(members_app, name="members")
app.add_typer(contracts_app, name="contracts")
app.add_typer(workspace_app, name="workspace")
app.add_typer(cycle_app, name="cycle")
git_app = typer.Typer(help="Локальные ветки, worktrees и готовность Git.", no_args_is_help=True)
github_app = typer.Typer(
    help="Подготовка PR офлайн; сеть только с --network и GITHUB_TOKEN.", no_args_is_help=True
)
app.add_typer(git_app, name="git")
app.add_typer(github_app, name="github")


def guarded(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except (DevBridgeError, ValidationError, SchemaError, OSError, ValueError) as exc:
            typer.echo(f"Ошибка: {exc}", err=True)
            raise typer.Exit(2) from None

    return wrapped


def output(value) -> None:
    typer.echo(json.dumps(value, ensure_ascii=False, indent=2))


def project(ctx: typer.Context) -> ProjectManager:
    return ProjectManager(ctx.obj["root"])


@app.callback(invoke_without_command=True)
def main(
    ctx: typer.Context,
    project_path: Annotated[
        Path, typer.Option("--project", "-p", help="Корень проекта; указывайте перед командой.")
    ] = Path("."),
    show_version: Annotated[
        bool, typer.Option("--version", help="Версия DevBridge.", is_eager=True)
    ] = False,
):
    if show_version:
        typer.echo(__version__)
        raise typer.Exit()
    ctx.obj = {"root": project_path.resolve()}


@app.command("init")
@guarded
def initialize(
    ctx: typer.Context,
    directory: Annotated[
        Path | None, typer.Argument(help="Новая папка; по умолчанию --project.")
    ] = None,
    name: Annotated[str | None, typer.Option(help="Название проекта.")] = None,
):
    """Создать локальный проект из встроенного шаблона для трёх участников, без сети."""
    root = directory.resolve() if directory is not None else ctx.obj["root"]
    created = ProjectManager.initialize(root, name)
    output({"initialized": str(created.root), "project": created.config.name})


@app.command()
@guarded
def doctor(ctx: typer.Context):
    """Проверить Python, зависимости, конфигурацию, документы и контрактный реестр."""
    current = project(ctx)
    current.documentation()
    tasks = TaskManager(current)
    for task in tasks.list():
        tasks.validate(task)
    issues = ContractManager(current).verify()
    for path in current.config.required_files:
        if not LocalStorage(current.root).path(path).is_file():
            issues.append(f"Missing required file: {path}")
    output(
        {
            "python": sys.version.split()[0],
            "python_supported": sys.version_info >= (3, 12),
            "dependencies": {
                name: version(name) for name in ("typer", "pydantic", "PyYAML", "jsonschema")
            },
            "project": current.config.name,
            "issues": issues,
            "storage": "Local shared directory only; no cross-computer synchronization",
        }
    )
    if issues or sys.version_info < (3, 12):
        raise typer.Exit(1)


@members_app.callback()
@guarded
def members(ctx: typer.Context):
    """Показать участников, модули, пути и текущие назначения задач."""
    if ctx.invoked_subcommand:
        return
    current = project(ctx)
    tasks = TaskManager(current).list()
    output(
        [
            {**m.model_dump(mode="json"), "tasks": [t.id for t in tasks if t.assignee == m.id]}
            for m in current.config.members
        ]
    )


@members_app.command("register")
@guarded
def register_member(
    ctx: typer.Context,
    file: Annotated[
        Path, typer.Argument(help="JSON/YAML с полями Member; изменения конфигурации доверенные.")
    ],
):
    member = Member.model_validate(LocalStorage(file.resolve().parent).read(file.name))
    project(ctx).register(member)
    output(member.model_dump(mode="json"))


@app.command()
@guarded
def tasks(
    ctx: typer.Context,
    member: Annotated[str | None, typer.Option(help="Фильтр ответственного.")] = None,
    status: Annotated[Status | None, typer.Option(help="Фильтр статуса.")] = None,
):
    """Показать задачи; результат — JSON для людей и будущего CI."""
    current = project(ctx)
    if member:
        current.member(member)
    output(
        [
            t.model_dump(mode="json")
            for t in TaskManager(current).list()
            if (not member or t.assignee == member) and (status is None or t.status == status)
        ]
    )


@task_app.command("create")
@guarded
def create_task(
    ctx: typer.Context,
    file: Annotated[
        Path, typer.Option("--file", "-f", help="JSON/YAML задачи; команды shell не допускаются.")
    ],
):
    """Создать одну задачу из файла; обязательная структура описана в docs/commands.md."""
    task = Task.model_validate(LocalStorage(file.resolve().parent).read(file.name))
    task.check_results = []
    output(TaskManager(project(ctx)).create(task).model_dump(mode="json"))


@task_app.command("claim")
@guarded
def claim_task(
    ctx: typer.Context,
    task_id: str,
    member: Annotated[str, typer.Option("--member", "-m", help="ID участника, например A.")],
):
    """Назначить участника; чужую занятую задачу перехватить нельзя."""
    output(TaskManager(project(ctx)).claim(task_id, member).model_dump(mode="json"))


@task_app.command("update")
@guarded
def update_task(ctx: typer.Context, task_id: str, status: Status):
    """Изменить статус с проверкой зависимостей, контрактов и готовности к review/done."""
    output(TaskManager(project(ctx)).update(task_id, status).model_dump(mode="json"))


@task_app.command("sync-contracts")
@guarded
def sync_task(ctx: typer.Context, task_id: str):
    """Явно обновить закреплённые версии; только backlog/ready/blocked."""
    output(TaskManager(project(ctx)).sync_contracts(task_id).model_dump(mode="json"))


@task_app.command("follow-up")
@guarded
def follow_up_task(ctx: typer.Context, original_id: str, new_id: str):
    """Создать новую backlog-задачу по архивной, сохранив исходную и зависимость."""
    output(TaskManager(project(ctx)).follow_up(original_id, new_id).model_dump(mode="json"))


@app.command()
@guarded
def context(
    ctx: typer.Context,
    task_id: str,
    output_path: Annotated[
        str | None,
        typer.Option(
            "--output",
            "-o",
            help="Относительный путь Markdown; рекомендуется .devbridge/contexts/TASK.md.",
        ),
    ] = None,
):
    """Сгенерировать полный персональный Markdown-контекст из текущих данных."""
    current = project(ctx)
    markdown = AgentContextManager(current).generate(task_id)
    if output_path:
        current.storage.write_text(output_path, markdown)
        typer.echo(str(LocalStorage(current.root).path(output_path)))
    else:
        typer.echo(markdown, nl=False)


@contracts_app.callback()
@guarded
def contracts(ctx: typer.Context):
    """Показать все контракты; проверить схемы, примеры и принятые контрольные суммы."""
    if ctx.invoked_subcommand:
        return
    manager = ContractManager(project(ctx))
    issues = manager.verify()
    output(
        {
            "contracts": [{"name": c.name, "version": c.version} for c in manager.list()],
            "issues": issues,
        }
    )
    if issues:
        raise typer.Exit(1)


@contracts_app.command("validate")
@guarded
def validate_payload(
    ctx: typer.Context,
    name: str,
    file: Path,
    side: Annotated[str, typer.Option(help="input или output.")] = "output",
):
    """Проверить результат/вход модуля по принятому контракту."""
    ContractManager(project(ctx)).validate_payload(
        name, LocalStorage(file.resolve().parent).read(file.name), side
    )
    output({"passed": True, "contract": name, "side": side})


@contracts_app.command("propose")
@guarded
def propose_contract(ctx: typer.Context, name: str):
    """Зафиксировать предложение; меняющиеся схемы требуют major-версии."""
    output(ContractManager(project(ctx)).propose(name))


@contracts_app.command("approve")
@guarded
def approve_contract(
    ctx: typer.Context, name: str, member: Annotated[str, typer.Option("--member", "-m")]
):
    """Локально заявить согласование участника для точной контрольной суммы."""
    output(ContractManager(project(ctx)).approve(name, member))


@contracts_app.command("accept")
@guarded
def accept_contract(ctx: typer.Context, name: str):
    """Принять контракт только после согласования всех участников."""
    ContractManager(project(ctx)).accept(name)
    output({"accepted": name})


@workspace_app.command("snapshot")
@guarded
def snapshot(
    ctx: typer.Context,
    task_id: str,
    replace: Annotated[
        bool, typer.Option(help="Явно отбросить старую контрольную точку и её результаты.")
    ] = False,
):
    """Снять состояние всей общей папки перед своей согласованной порцией изменений."""
    current = project(ctx)
    task = TaskManager(current).get(task_id)
    if not task.assignee:
        raise DevBridgeError("Claim task before creating a checkpoint")
    result = WorkspaceManager(current).snapshot(task, replace)
    output({"task_id": task_id, "files": len(result["files"]), "created_at": result["created_at"]})


@workspace_app.command("prepare")
@guarded
def prepare_workspace(ctx: typer.Context):
    """Создать первый локальный baseline после копирования/checkout; существующий не заменяется."""
    current = project(ctx)
    with current.storage.transaction():
        cycles = IntegrationCycleManager(current)
        cycles.journal.require_clear()
        if cycles.catalog():
            raise DevBridgeError(
                "Cycle history exists; restore original state or use cycle recover, never reset baseline"
            )
        if ".devbridge/baseline.json" in current.storage.keys(".devbridge"):
            raise DevBridgeError("Local baseline already exists; it cannot be silently reset")
        issues = ContractManager(current).verify()
        for task in TaskManager(current).list():
            issues += ContractManager(current).check_pins(task)
            if task.status != Status.backlog:
                issues.append(
                    f"{task.id}: prepare requires backlog tasks; restore work evidence for active/completed tasks"
                )
        if issues:
            raise DevBridgeError("; ".join(issues))
        current.storage.write(".devbridge/baseline.json", WorkspaceManager(current).tree())
    output({"prepared": str(current.root)})


@workspace_app.command("check")
@guarded
def check_workspace(ctx: typer.Context, task_id: str):
    """Проверить добавленные, изменённые и удалённые файлы; сохранить результат."""
    current = project(ctx)
    result = WorkspaceManager(current).check(TaskManager(current).get(task_id))
    output(result)
    if not result["passed"]:
        raise typer.Exit(1)


@workspace_app.command("approve")
@guarded
def approve_shared(
    ctx: typer.Context, task_id: str, member: Annotated[str, typer.Option("--member", "-m")]
):
    """Согласовать точные изменения общих ресурсов для задачи."""
    current = project(ctx)
    output(WorkspaceManager(current).approve(TaskManager(current).get(task_id), member))


@app.command()
@guarded
def validate(
    ctx: typer.Context,
    task_id: Annotated[
        str | None,
        typer.Option("--task", help="Дополнительно проверить изменения конкретной задачи."),
    ] = None,
):
    """Проверить структуру, версии, зависимости и отсутствие неподтверждённых изменений."""
    current = project(ctx)
    if task_id:
        specific = WorkspaceManager(current).check(TaskManager(current).get(task_id))
    else:
        specific = None
    result = IntegrationManager(current).validate()
    if specific and not specific["passed"]:
        result["passed"] = False
        result["issues"].extend(specific["conflicts"])
    output(result)
    if not result["passed"]:
        raise typer.Exit(1)


@app.command("test")
@guarded
def test_project(
    ctx: typer.Context,
    check: Annotated[
        list[str] | None, typer.Option(help="Имя доверенной проверки; можно повторять.")
    ] = None,
):
    """Запустить только команды из доверенного devbridge.yaml, без shell."""
    current = project(ctx)
    with current.storage.transaction():
        result = IntegrationManager(current).run_checks(check)
    output(result)
    if not result["passed"]:
        raise typer.Exit(1)


@app.command()
@guarded
def status(ctx: typer.Context):
    """Краткое состояние проекта, задач и технических проверок."""
    current = project(ctx)
    all_tasks = TaskManager(current).list()
    output(
        {
            "project": current.config.name,
            "members": len(current.config.members),
            "tasks": {s.value: sum(t.status == s for t in all_tasks) for s in Status},
            "validation": IntegrationManager(current).validate(),
            "cycle": (
                cycle.model_dump(mode="json")
                if (cycle := IntegrationCycleManager(current).current())
                else None
            ),
        }
    )


@app.command()
@guarded
def report(
    ctx: typer.Context,
    run_tests: Annotated[
        bool, typer.Option(help="Заново выполнить все доверенные проверки перед отчётом.")
    ] = False,
):
    """Сохранить reports/integration.json и .md; exit 1, пока интеграция не готова."""
    current = project(ctx)
    with current.storage.transaction():
        result = IntegrationManager(current).report(run_tests)
    output(
        {
            "integration_ready": result["integration_ready"],
            "pending_tasks": result["pending_tasks"],
            "validation": result["validation"],
            "reports": [
                str(current.root / "reports/integration.json"),
                str(current.root / "reports/integration.md"),
            ],
        }
    )
    if not result["integration_ready"]:
        raise typer.Exit(1)


@cycle_app.command("start")
@guarded
def start_cycle(
    ctx: typer.Context,
    name: Annotated[str | None, typer.Option(help="Название цикла.")] = None,
    description: Annotated[str, typer.Option(help="Описание цикла.")] = "",
    task: Annotated[
        list[str] | None, typer.Option("--task", help="Включить backlog-задачу; можно повторять.")
    ] = None,
):
    """Начать первый/следующий цикл. Первый вызов безопасно импортирует состояние 0.1."""
    output(
        IntegrationCycleManager(project(ctx)).start(name, description, task).model_dump(mode="json")
    )


@cycle_app.command("migrate")
@guarded
def migrate_cycles(
    ctx: typer.Context, name: Annotated[str, typer.Option()] = "Imported development"
):
    """Идемпотентно импортировать legacy baseline и свидетельства с резервной копией."""
    output(IntegrationCycleManager(project(ctx)).migrate(name).model_dump(mode="json"))


@cycle_app.command("status")
@guarded
def cycle_status(ctx: typer.Context):
    cycle = IntegrationCycleManager(project(ctx)).current()
    output(
        cycle.model_dump(mode="json")
        if cycle
        else {"format": "legacy", "next_step": "cycle start or cycle migrate"}
    )


@cycle_app.command("add-task")
@guarded
def add_cycle_task(ctx: typer.Context, task_id: str):
    output(IntegrationCycleManager(project(ctx)).add_task(task_id).model_dump(mode="json"))


@cycle_app.command("close")
@guarded
def close_cycle(
    ctx: typer.Context,
    run_tests: Annotated[
        bool, typer.Option(help="Запустить обязательные проверки перед фиксацией.")
    ] = False,
):
    """Проверить текущий цикл и атомарно опубликовать запечатанный архив."""
    result = IntegrationCycleManager(project(ctx)).close(run_tests)
    output(result)
    if not result["completed"]:
        raise typer.Exit(1)


@cycle_app.command("history")
@guarded
def cycle_history(ctx: typer.Context):
    output([c.model_dump(mode="json") for c in IntegrationCycleManager(project(ctx)).history()])


@cycle_app.command("show")
@guarded
def show_cycle(ctx: typer.Context, number: int):
    output(IntegrationCycleManager(project(ctx)).show(number).model_dump(mode="json"))


@cycle_app.command("verify")
@guarded
def verify_cycles(ctx: typer.Context):
    issues = IntegrationCycleManager(project(ctx)).verify()
    output({"passed": not issues, "issues": issues})
    if issues:
        raise typer.Exit(1)


@cycle_app.command("recover")
@guarded
def recover_cycles(ctx: typer.Context):
    """Продолжить прерванную операцию по журналу без сброса истории."""
    output({"recovered": IntegrationCycleManager(project(ctx)).recover()})


@cycle_app.command("bind-git")
@guarded
def bind_git_cycle(ctx: typer.Context, revision: str):
    """Привязать существующий baseline к совпадающей Git-ревизии без сброса истории."""
    output(IntegrationCycleManager(project(ctx)).bind_git(revision).model_dump(mode="json"))


def git_adapter(ctx: typer.Context) -> GitAdapter:
    adapter = GitAdapter.discover(ctx.obj["root"])
    if not adapter:
        raise DevBridgeError("No Git repository at project root; use git init")
    return adapter


@git_app.command("init")
@guarded
def initialize_git(ctx: typer.Context):
    """Создать main, сохранив существующие Git-данные; без коммита и сети."""
    output(GitAdapter(ctx.obj["root"]).initialize())


@git_app.command("origin")
@guarded
def git_origin(ctx: typer.Context, url: str):
    """Настроить origin; существующий другой адрес не заменяется."""
    git_adapter(ctx).configure_origin(url)
    output({"configured": True})


@git_app.command("status")
@guarded
def git_status(ctx: typer.Context):
    output(git_adapter(ctx).state())


@git_app.command("diff")
@guarded
def git_diff(ctx: typer.Context, base: str, head: str | None = None):
    output([asdict(c) for c in git_adapter(ctx).diff(base, head)])


@git_app.command("branches")
@guarded
def git_branches(ctx: typer.Context, base: str = "main", head: str = "HEAD"):
    adapter = git_adapter(ctx)
    output(
        {
            **adapter.branch_state(base, head),
            "conflicts": adapter.conflicts(base, head),
            "branches": adapter.branches(),
        }
    )


def branch_task(ctx: typer.Context, task_id: str, member: str):
    current = project(ctx)
    person = current.member(member)
    task = TaskManager(current).get(task_id)
    TaskManager(current).validate(task)
    if person.direction != task.direction or task.assignee not in {None, member}:
        raise DevBridgeError("Member does not match task assignment/direction")
    return task


@git_app.command("branch")
@guarded
def git_branch(
    ctx: typer.Context, task_id: str, member: Annotated[str, typer.Option()], base: str = "HEAD"
):
    branch_task(ctx, task_id, member)
    output({"branch": git_adapter(ctx).create_task_branch(member, task_id, base)})


@git_app.command("worktree-add")
@guarded
def git_worktree_add(
    ctx: typer.Context,
    task_id: str,
    destination: Path,
    member: Annotated[str, typer.Option()],
    base: str = "HEAD",
):
    branch_task(ctx, task_id, member)
    output(git_adapter(ctx).add_worktree(destination, member, task_id, base))


@git_app.command("worktrees")
@guarded
def git_worktrees(ctx: typer.Context):
    output(git_adapter(ctx).worktrees())


@git_app.command("worktree-remove")
@guarded
def git_worktree_remove(ctx: typer.Context, destination: Path):
    git_adapter(ctx).remove_worktree(destination)
    output({"removed": str(destination.resolve())})


@git_app.command("ready")
@guarded
def git_ready(ctx: typer.Context, task_id: str, base: str = "main", head: str | None = None):
    result = GitIntegrationManager(project(ctx)).readiness(task_id, base, head)
    output(result)
    if not result["passed"]:
        raise typer.Exit(1)


@git_app.command("prepare")
@guarded
def git_prepare(ctx: typer.Context, task_id: str, base: str = "HEAD"):
    """Новый чистый checkout backlog-задачи; прошлые receipts не импортируются."""
    output(GitIntegrationManager(project(ctx)).prepare_workspace(task_id, base))


@git_app.command("approve")
@guarded
def git_approve(
    ctx: typer.Context,
    task_id: str,
    member: Annotated[str, typer.Option()],
    base: str = "main",
    head: str | None = None,
):
    """Локальное согласование точного diff; личность и GitHub review не подтверждает."""
    output(GitIntegrationManager(project(ctx)).approve(task_id, member, base, head))


@git_app.command("record-task")
@guarded
def git_record_task(ctx: typer.Context, task_id: str, revision: str, base: str | None = None):
    """Перепроверить уже интегрированную ревизию задачи; .devbridge коллег не переносится."""
    output(GitIntegrationManager(project(ctx)).record_task(task_id, revision, base))


@github_app.command("status")
@guarded
def github_status(repository: str, network: bool = False):
    adapter = GitHubAdapter(repository, network=network)
    output(adapter.repository_info() if adapter.enabled else adapter.state())


@github_app.command("link-issue")
@guarded
def github_link_issue(
    ctx: typer.Context, task_id: str, number: int, repository: str, network: bool = False
):
    output(GitHubAdapter(repository, network=network).link_issue(project(ctx), task_id, number))


@github_app.command("pr")
@guarded
def github_pr(
    ctx: typer.Context,
    task_id: str,
    repository: str,
    base: str = "main",
    issue: int | None = None,
    create: bool = False,
    network: bool = False,
):
    """Подготовить draft PR. --create --network явно отправляет его в GitHub."""
    current = project(ctx)
    task = TaskManager(current).get(task_id)
    adapter = GitHubAdapter(repository, network=network)
    prepared = adapter.prepare_pull_request(task, git_adapter(ctx).current_branch(), base, issue)
    if create:
        if not GitIntegrationManager(current).readiness(task_id, base)["passed"]:
            raise DevBridgeError("Git readiness must pass before creating a Pull Request")
        output(adapter.create_pull_request(prepared))
    else:
        output(prepared)


@github_app.command("checks")
@guarded
def github_checks(repository: str, revision: str, network: bool = False):
    output(GitHubAdapter(repository, network=network).checks(revision))


@github_app.command("reviews")
@guarded
def github_reviews(repository: str, number: int, network: bool = False):
    output(GitHubAdapter(repository, network=network).reviews(number))


@github_app.command("permission")
@guarded
def github_permission(
    repository: str,
    number: int,
    revision: str,
    check: Annotated[list[str], typer.Option()],
    reviewer: Annotated[list[str], typer.Option()],
    network: bool = False,
):
    result = GitHubAdapter(repository, network=network).merge_permission(
        number, revision, required_checks=check, required_reviewers=reviewer
    )
    output(result)
    if not result["allowed"]:
        raise typer.Exit(1)
