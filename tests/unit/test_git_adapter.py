import subprocess

import pytest

from devbridge.errors import DevBridgeError
from devbridge.version_control import GitAdapter


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    adapter = GitAdapter(root)
    adapter.initialize()
    adapter._run("config", "user.name", "Local test author")
    adapter._run("config", "user.email", "local@example.invalid")
    adapter._run("config", "core.autocrlf", "false")
    (root / "data.txt").write_text("base\n", encoding="utf-8")
    adapter._run("add", ".")
    adapter._run("commit", "-m", "Initial local fixture")
    return adapter


def test_init_preserves_history_and_origin(repo):
    before = repo.resolve()
    repo.initialize()
    assert repo.state()["branch"] == "main"
    assert repo.resolve() == before
    assert repo.state()["author"]["name"] == "Local test author"
    assert repo.state()["identity_verified"] is False
    url = "https://github.com/Hillariot/GenealogicalProject.git"
    repo.configure_origin(url)
    repo.configure_origin(url)
    with pytest.raises(DevBridgeError, match="retained"):
        repo.configure_origin("https://github.com/other/repository.git")
    assert repo.resolve() == before  # A remote URL never implies network traffic.


def test_unborn_detached_and_nested_discovery(tmp_path, repo):
    empty = tmp_path / "empty"
    empty.mkdir()
    adapter = GitAdapter(empty)
    assert not adapter.is_repository()
    assert adapter.initialize()["revision"] is None
    assert GitAdapter.discover(repo.root / "nested") is None
    repo._run("checkout", "--detach", repo.resolve())
    assert repo.current_branch() is None


def test_changed_files_add_modify_delete_and_rename(repo):
    base = repo.resolve()
    (repo.root / "new file.txt").write_text("new", encoding="utf-8")
    (repo.root / "data.txt").write_text("modified", encoding="utf-8")
    assert {c.path for c in repo.diff(base)} == {"data.txt", "new file.txt"}
    repo._run("add", ".")
    repo._run("commit", "-m", "Update")
    repo._run("mv", "new file.txt", "renamed.txt")
    assert any(c.get("original_path") == "new file.txt" for c in repo.changed_files())
    (repo.root / "data.txt").unlink()
    changes = {c.path: c.kind for c in repo.diff(base)}
    assert changes["data.txt"] == "deleted"
    assert changes["renamed.txt"] == "added"
    assert repo.project_tree(base)["data.txt"]


def test_three_branches_and_worktree_lifecycle(repo, tmp_path):
    original = repo.resolve()
    paths = []
    for member in "ABC":
        path = tmp_path / f"worktree-{member}"
        result = repo.add_worktree(path, member, f"T-{member}")
        paths.append(path)
        assert member in result["branch"] and f"T-{member}" in result["branch"]
        adapter = GitAdapter(path)
        assert adapter.is_repository()
        assert adapter.resolve() == original
        (path / f"{member}.txt").write_text(member, encoding="utf-8")
        adapter._run("add", ".")
        adapter._run("commit", "-m", f"Task {member}")
    assert len(repo.worktrees()) == 4
    assert len(repo.branches()) == 4
    assert repo.resolve() == original
    assert repo.branch_state("main", "devbridge/A/T-A")["ahead"] == 1
    for path in paths:
        repo.remove_worktree(path)
        assert not path.exists()
    assert len(repo.worktrees()) == 1


def test_worktree_removal_protects_data(repo, tmp_path):
    path = tmp_path / "worktree"
    repo.add_worktree(path, "A", "T-A")
    (path / "uncommitted.txt").write_text("retain", encoding="utf-8")
    with pytest.raises(DevBridgeError, match="uncommitted"):
        repo.remove_worktree(path)
    assert path.exists()
    with pytest.raises(DevBridgeError, match="main/current"):
        repo.remove_worktree(repo.root)
    with pytest.raises(DevBridgeError, match="not registered"):
        repo.remove_worktree(tmp_path / "other")
    with pytest.raises(DevBridgeError, match="outside"):
        repo.add_worktree(repo.root / "nested", "B", "T-B")


def test_conflicts_without_mutating_index_or_working_tree(repo):
    repo.create_task_branch("A", "T-A")
    repo._run("checkout", "devbridge/A/T-A")
    (repo.root / "data.txt").write_text("A\n", encoding="utf-8")
    repo._run("add", ".")
    repo._run("commit", "-m", "A")
    repo._run("checkout", "main")
    (repo.root / "data.txt").write_text("main\n", encoding="utf-8")
    repo._run("add", ".")
    repo._run("commit", "-m", "Main")
    before = repo.state()
    assert "data.txt" in repo.conflicts("main", "devbridge/A/T-A")
    assert repo.state() == before


def test_invalid_revisions_paths_and_git_failures(repo, monkeypatch):
    for revision in ("--upload-pack=malicious", "", "HEAD\n"):
        with pytest.raises(DevBridgeError):
            repo.resolve(revision)
    with pytest.raises(DevBridgeError):
        repo.resolve("missing-remote/main")
    with pytest.raises(DevBridgeError):
        repo.create_task_branch("../A", "T-A")
    with pytest.raises(ValueError):
        repo.read_file("HEAD", "../secret")

    def missing(*args, **kwargs):
        assert kwargs["shell"] is False
        raise FileNotFoundError("do not leak process environment")

    monkeypatch.setattr(subprocess, "run", missing)
    with pytest.raises(DevBridgeError, match="unavailable"):
        repo.state()


def test_git_timeout_is_actionable(repo, monkeypatch):
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("git", 30)

    monkeypatch.setattr(subprocess, "run", timeout)
    with pytest.raises(DevBridgeError, match="timed out"):
        repo.resolve()


def test_ignored_worktree_files_are_preserved(repo, tmp_path):
    (repo.root / ".gitignore").write_text("local-data/\n", encoding="utf-8")
    repo._run("add", ".")
    repo._run("commit", "-m", "Ignore local data")
    path = tmp_path / "protected-worktree"
    repo.add_worktree(path, "A", "T-A")
    (path / "local-data").mkdir()
    (path / "local-data/notes.txt").write_text("retain", encoding="utf-8")
    with pytest.raises(DevBridgeError, match="ignored local"):
        repo.remove_worktree(path)
    assert (path / "local-data/notes.txt").read_text() == "retain"
