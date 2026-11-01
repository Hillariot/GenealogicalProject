"""Local Git CLI adapter. No implicit fetch, push, merge, shell or identity claims."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

import yaml

from devbridge.config import ProjectConfig, relative_path, safe_path, within
from devbridge.errors import DevBridgeError
from devbridge.version_control import FileChange, VersionControlAdapter

REVISION = re.compile(r"^[0-9a-f]{40}(?:[0-9a-f]{24})?$")


class GitAdapter(VersionControlAdapter):
    def __init__(self, root: Path, timeout: int = 30):
        self.root, self.timeout = root.resolve(), timeout

    def _run(
        self, *args: str, allowed: tuple[int, ...] = (0,), input_data: bytes | None = None
    ) -> subprocess.CompletedProcess:
        env = os.environ.copy()
        for name in list(env):
            if name.startswith("GIT_"):
                env.pop(name)
        env.update(GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0", LC_ALL="C")
        try:
            result = subprocess.run(
                [
                    "git",
                    "-c",
                    "core.hooksPath=" + os.devnull,
                    "-c",
                    "core.fsmonitor=false",
                    "-c",
                    "protocol.allow=never",
                    "--no-pager",
                    *args,
                ],
                cwd=self.root,
                env=env,
                shell=False,
                stdin=subprocess.DEVNULL if input_data is None else None,
                input=input_data,
                capture_output=True,
                timeout=self.timeout,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise DevBridgeError(f"Git unavailable or timed out ({type(exc).__name__})") from None
        if result.returncode not in allowed:
            # Git output/remote URLs can contain credentials: never echo them into reports.
            raise DevBridgeError(f"Git {args[0]} failed (exit {result.returncode})")
        return result

    def is_repository(self) -> bool:
        result = self._run("rev-parse", "--show-toplevel", allowed=(0, 128))
        return (
            result.returncode == 0
            and Path(os.fsdecode(result.stdout).strip()).resolve() == self.root
        )

    @classmethod
    def discover(cls, root: Path) -> GitAdapter | None:
        # An example inside another repository must remain a local project.
        if not (root / ".git").exists():
            return None
        adapter = cls(root)
        if not adapter.is_repository():
            raise DevBridgeError("Invalid Git repository at project root")
        return adapter

    def initialize(self, branch: str = "main") -> dict:
        if (self.root / ".git").exists():
            if not self.is_repository():
                raise DevBridgeError("Existing .git is not a valid repository; retained unchanged")
        else:
            self._run("check-ref-format", "--branch", branch)
            self._run("init", "--initial-branch=" + branch, ".")
        return self.state()

    def resolve(self, revision: str = "HEAD") -> str:
        if not revision or revision.startswith("-") or any(c in revision for c in "\x00\n\r"):
            raise DevBridgeError("Invalid Git revision")
        value = self._run("rev-parse", "--verify", "--end-of-options", revision + "^{commit}")
        sha = value.stdout.decode("ascii").strip()
        if not REVISION.fullmatch(sha):
            raise DevBridgeError("Invalid Git commit ID")
        return sha

    def current_branch(self) -> str | None:
        result = self._run("symbolic-ref", "--quiet", "--short", "HEAD", allowed=(0, 1))
        return os.fsdecode(result.stdout).strip() or None

    def changed_files(self) -> list[dict]:
        data = self._run("status", "--porcelain=v1", "-z", "--untracked-files=all").stdout
        records, result = iter(data.split(b"\0")), []
        for row in records:
            if not row:
                continue
            status, path = row[:2].decode("ascii"), relative_path(os.fsdecode(row[3:]))
            change = {"path": path, "status": status}
            if "R" in status or "C" in status:
                change["original_path"] = relative_path(os.fsdecode(next(records)))
            result.append(change)
        return result

    def state(self) -> dict:
        if not self.is_repository():
            raise DevBridgeError("Not a Git repository root")
        result = self._run("rev-parse", "--verify", "HEAD", allowed=(0, 128))
        revision = result.stdout.decode("ascii").strip() if result.returncode == 0 else None
        author = None
        if revision:
            fields = (
                self._run("show", "-s", "--format=%an%x00%ae", revision)
                .stdout.rstrip(b"\n")
                .split(b"\0")
            )
            author = {"name": os.fsdecode(fields[0]), "email": os.fsdecode(fields[1])}
        changes = self.changed_files()
        return {
            "backend": "git",
            "branch": self.current_branch(),
            "revision": revision,
            "author": author,
            "clean": not changes,
            "changed_files": changes,
            "identity_verified": False,
        }

    def revision_tree(self, revision: str) -> dict[str, str]:
        sha = self.resolve(revision)
        result = {}
        for entry in self._run("ls-tree", "-r", "-z", "--full-tree", sha).stdout.split(b"\0"):
            if not entry:
                continue
            metadata, raw_path = entry.split(b"\t", 1)
            mode, kind, oid = metadata.split()
            if kind != b"blob" or mode == b"120000":
                raise DevBridgeError(
                    "Submodules and symbolic links are unsupported in managed Git trees"
                )
            result[relative_path(os.fsdecode(raw_path))] = oid.decode("ascii")
        return result

    def read_file(self, revision: str, path: str) -> bytes:
        sha = revision if REVISION.fullmatch(revision) else self.resolve(revision)
        return self._run("show", sha + ":" + relative_path(path)).stdout

    def project_tree(self, revision: str) -> dict[str, str]:
        from devbridge.workspace import IGNORED_DIRECTORIES, MANAGED_ROOTS

        sha = self.resolve(revision)
        tree = {
            path: oid
            for path, oid in self.revision_tree(sha).items()
            if not set(Path(path).parts) & IGNORED_DIRECTORIES
            and Path(path).parts[0] not in MANAGED_ROOTS
            and path != "devbridge.contracts.lock.json"
            and Path(path).suffix not in {".pyc", ".pyo"}
        }
        if not tree:
            return {}
        ids = sorted(set(tree.values()))
        data = self._run(
            "cat-file", "--batch", input_data=("\n".join(ids) + "\n").encode("ascii")
        ).stdout
        hashes, offset = {}, 0
        for oid in ids:
            end = data.index(b"\n", offset)
            _, kind, size = data[offset:end].split()
            if kind != b"blob":
                raise DevBridgeError("Expected Git blob")
            offset = end + 1
            hashes[oid] = hashlib.sha256(data[offset : offset + int(size)]).hexdigest()
            offset += int(size) + 1
        return {path: hashes[oid] for path, oid in tree.items()}

    def working_tree(self) -> dict[str, str]:
        paths = self._run("ls-files", "-z", "--cached", "--others", "--exclude-standard").stdout
        algorithm = self._run("rev-parse", "--show-object-format").stdout.decode().strip()
        result = {}
        for raw_path in set(paths.split(b"\0")) - {b""}:
            name = relative_path(os.fsdecode(raw_path))
            path = safe_path(self.root, name)
            if path.is_symlink() or path.is_junction():
                raise DevBridgeError(f"Unsupported link: {name}")
            if path.is_file():
                # Do not run clean filters configured by a repository.
                content = path.read_bytes()
                oid = hashlib.new(
                    algorithm, f"blob {len(content)}\0".encode() + content
                ).hexdigest()
                result[name] = oid
        return result

    def changes(self, baseline: dict[str, str]) -> list[FileChange]:
        return self._differences(baseline, self.working_tree())

    @staticmethod
    def _differences(before: dict[str, str], after: dict[str, str]) -> list[FileChange]:
        return [
            FileChange(
                path,
                "added" if path not in before else "deleted" if path not in after else "modified",
                before.get(path),
                after.get(path),
            )
            for path in sorted(before.keys() | after.keys())
            if before.get(path) != after.get(path)
        ]

    def diff(self, base: str, head: str | None = None) -> list[FileChange]:
        return self._differences(
            self.revision_tree(base), self.revision_tree(head) if head else self.working_tree()
        )

    def branch_state(self, base: str = "main", head: str = "HEAD") -> dict:
        base_sha, head_sha = self.resolve(base), self.resolve(head)
        counts = self._run(
            "rev-list", "--left-right", "--count", base_sha + "..." + head_sha
        ).stdout.split()
        ancestor = self._run("merge-base", base_sha, head_sha).stdout.decode("ascii").strip()
        return {
            "base": base_sha,
            "head": head_sha,
            "merge_base": ancestor,
            "behind": int(counts[0]),
            "ahead": int(counts[1]),
        }

    def branches(self) -> list[dict]:
        current = self.current_branch()
        rows = self._run(
            "for-each-ref",
            "--format=%(refname:short)%00%(objectname)%00%(upstream:short)",
            "refs/heads/",
        ).stdout.splitlines()
        result = []
        for row in rows:
            name, revision, upstream = (os.fsdecode(value) for value in row.split(b"\0"))
            result.append(
                {
                    "name": name,
                    "revision": revision,
                    "current": name == current,
                    "upstream": upstream or None,
                    "remote_freshness_verified": False,
                }
            )
        return result

    def conflicts(self, base: str, head: str = "HEAD") -> list[str]:
        # merge-tree computes a merge without touching the index, worktree or branch.
        result = self._run(
            "merge-tree",
            "--write-tree",
            "--name-only",
            "-z",
            self.resolve(base),
            self.resolve(head),
            allowed=(0, 1),
        )
        if result.returncode == 0:
            return []
        fields = result.stdout.split(b"\0")[1:]
        paths = []
        for field in fields:
            if not field:
                break
            paths.append(relative_path(os.fsdecode(field)))
        return paths or ["Git reports a merge conflict"]

    @staticmethod
    def task_branch(member_id: str, task_id: str) -> str:
        if any(
            not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", value)
            for value in (member_id, task_id)
        ):
            raise DevBridgeError("Invalid member/task ID for branch")
        return f"devbridge/{member_id}/{task_id}"

    def create_task_branch(self, member_id: str, task_id: str, base: str = "HEAD") -> str:
        name = self.task_branch(member_id, task_id)
        self._run("branch", name, self.resolve(base))
        return name

    def worktrees(self) -> list[dict]:
        records, current = [], {}
        for raw in self._run("worktree", "list", "--porcelain", "-z").stdout.split(b"\0"):
            if not raw:
                if current:
                    records.append(current)
                    current = {}
                continue
            key, _, value = os.fsdecode(raw).partition(" ")
            current[key] = value or True
        if current:
            records.append(current)
        return records

    def add_worktree(
        self, destination: Path, member_id: str, task_id: str, base: str = "HEAD"
    ) -> dict:
        destination = destination.resolve()
        if (
            destination.is_relative_to(self.root)
            or self.root.is_relative_to(destination)
            or destination.exists()
        ):
            raise DevBridgeError("Worktree requires a new directory outside the current repository")
        branch = self.task_branch(member_id, task_id)
        self._run("worktree", "add", "-b", branch, str(destination), self.resolve(base))
        return {"path": str(destination), "branch": branch}

    def remove_worktree(self, destination: Path) -> None:
        destination = destination.resolve()
        registered = self.worktrees()
        if (
            not registered
            or destination == Path(registered[0]["worktree"]).resolve()
            or destination == self.root
        ):
            raise DevBridgeError("Cannot remove the main/current worktree")
        if str(destination) not in {str(Path(w["worktree"]).resolve()) for w in registered}:
            raise DevBridgeError("Worktree is not registered in this repository")
        if GitAdapter(destination).changed_files():
            raise DevBridgeError("Worktree has uncommitted files; retained unchanged")
        # Ignored local cycle archives are valuable too: require an explicit backup/removal.
        if (destination / ".devbridge").exists():
            raise DevBridgeError("Back up local .devbridge state before removing this worktree")
        if (
            GitAdapter(destination)
            ._run("ls-files", "--others", "--ignored", "--exclude-standard", "-z")
            .stdout
        ):
            raise DevBridgeError("Worktree contains ignored local files; retained unchanged")
        self._run("worktree", "remove", str(destination))

    def configure_origin(self, url: str) -> None:
        if not re.fullmatch(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\.git", url):
            raise DevBridgeError("Origin must be a credential-free GitHub HTTPS repository URL")
        result = self._run("remote", "get-url", "origin", allowed=(0, 2))
        if result.returncode == 0:
            if result.stdout.decode().strip() != url:
                raise DevBridgeError("Existing origin differs; retained unchanged")
        else:
            self._run("remote", "add", "origin", url)

    def readiness(
        self, project, task, base: str, approvals: dict | None = None, *, head: str | None = None
    ) -> dict:
        from dataclasses import asdict

        from devbridge.contracts import ContractManager, digest

        policy = ProjectConfig.model_validate(
            yaml.safe_load(self.read_file(base, "devbridge.yaml"))
        )
        member = next((m for m in policy.members if m.id == task.assignee), None)
        if not member:
            raise DevBridgeError("Claim the task first")
        branch = self.branch_state(base, head or "HEAD")
        changes = self.diff(branch["merge_base"], branch["head"] if head else None)
        shared_paths = (
            set(policy.shared_paths)
            | set(project.config.shared_paths)
            | {
                "devbridge.yaml",
                "devbridge.contracts.lock.json",
            }
        )
        shared, issues = [], []
        for change in changes:
            if change.path == f"tasks/{task.id}.json":
                continue  # The task's own lifecycle metadata travels with its branch.
            if any(within(change.path, path) for path in shared_paths):
                shared.append(asdict(change))
            if not any(within(change.path, path) for path in task.allowed_paths):
                issues.append(f"{change.path}: outside task paths")
            if not any(
                within(change.path, path) for path in [*member.allowed_paths, *shared_paths]
            ):
                issues.append(f"{change.path}: owned by another module")
        checksum = digest(
            {
                "base": branch["base"],
                "head": branch["head"],
                "task": task.model_dump(mode="json"),
                "shared": shared,
            }
        )
        if shared and (
            not approvals
            or approvals.get("sha256") != checksum
            or {m.id for m in [*policy.members, *project.config.members]}
            - set(approvals.get("approvals", []))
        ):
            issues.append(
                "Shared changes require fresh local approvals from every member and GitHub review"
            )
        contracts = ContractManager(project)
        issues += (
            contracts.verify()
            + contracts.check_pins(task)
            + self.contract_issues(project, branch["base"])
        )
        conflicts = self.conflicts(branch["base"], branch["head"])
        issues += [f"Merge conflict: {path}" for path in conflicts]
        if head is None and self.current_branch() != self.task_branch(member.id, task.id):
            issues.append("Branch must contain the assigned member and task IDs")
        if self.changed_files():
            issues.append("Commit all changes before integration")
        return {
            **branch,
            "task_id": task.id,
            "changes": [asdict(c) for c in changes],
            "shared_checksum": checksum,
            "shared_changes": shared,
            "passed": not issues,
            "issues": sorted(set(issues)),
            "github_review_verified": False,
            "identity_verified": False,
        }

    def contract_issues(self, project, base: str) -> list[str]:
        from devbridge.config import Contract
        from devbridge.contracts import ContractManager, compatibility

        old = json.loads(self.read_file(base, "devbridge.contracts.lock.json"))
        current = ContractManager(project).registry()
        policy = ProjectConfig.model_validate(
            yaml.safe_load(self.read_file(base, "devbridge.yaml"))
        )
        members = {m.id for m in [*policy.members, *project.config.members]}
        issues = []
        for name in old.keys() | current.keys():
            before, after = old.get(name), current.get(name)
            if before and not after:
                issues.append(f"Accepted contract removed since Git baseline: {name}")
            elif not before or before["sha256"] != after["sha256"]:
                if members - set(after.get("approvals", [])):
                    issues.append(
                        f"Contract {name}: every member must approve the exact new checksum"
                    )
                if before:
                    previous, candidate = (
                        Contract.model_validate(before["contract"]),
                        Contract.model_validate(after["contract"]),
                    )
                    old_version, new_version = (
                        tuple(map(int, previous.version.split("."))),
                        tuple(map(int, candidate.version.split("."))),
                    )
                    if new_version <= old_version or (
                        compatibility(previous, candidate) and new_version[0] <= old_version[0]
                    ):
                        issues.append(
                            f"Contract {name}: incompatible or non-increasing version since Git baseline"
                        )
        return issues
