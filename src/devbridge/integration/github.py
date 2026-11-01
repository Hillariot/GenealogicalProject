"""Opt-in GitHub REST boundary. Offline PR preparation never requires credentials."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from devbridge.errors import DevBridgeError
from devbridge.version_control.git import REVISION


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class GitHubAdapter:
    def __init__(
        self,
        repository: str,
        *,
        network: bool = False,
        token: str | None = None,
        transport: Callable | None = None,
    ):
        if not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]{1,100}", repository
        ) or repository.split("/")[-1] in {".", ".."}:
            raise DevBridgeError("Use a GitHub repository in owner/repo format")
        self.repository, self.network = repository, network
        self._token = token if token is not None else os.environ.get("GITHUB_TOKEN")
        self._transport = transport

    @property
    def enabled(self) -> bool:
        return bool(self.network and self._token)

    def state(self) -> dict:
        return {
            "repository": self.repository,
            "network_enabled": self.enabled,
            "automatic_merge": False,
        }

    def _request(self, method: str, path: str, payload: dict | None = None):
        if not self.enabled:
            raise DevBridgeError(
                "GitHub network operations disabled; opt in and set GITHUB_TOKEN in the environment"
            )
        if self._transport:
            return self._transport(method, path, payload)
        request = Request(
            "https://api.github.com/repos/" + self.repository + path,
            data=json.dumps(payload).encode() if payload is not None else None,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": "Bearer " + self._token,
                "X-GitHub-Api-Version": "2026-03-10",
                "Content-Type": "application/json",
                "User-Agent": "DevBridge/0.3.0",
            },
            method=method,
        )
        try:
            with build_opener(NoRedirect()).open(request, timeout=30) as response:
                raw = response.read(8 * 1024 * 1024 + 1)
                if len(raw) > 8 * 1024 * 1024:
                    raise DevBridgeError("GitHub response exceeds size limit")
                return json.loads(raw)
        except HTTPError as exc:
            raise DevBridgeError(
                f"GitHub returned HTTP {exc.code}; check access, rate limits and repository settings"
            ) from None
        except (URLError, OSError, ValueError):
            raise DevBridgeError(
                "GitHub request failed; local functions remain available"
            ) from None

    def _pages(self, path: str, key: str | None = None) -> list:
        result = []
        for page in range(1, 101):
            response = self._request(
                "GET", f"{path}{'&' if '?' in path else '?'}per_page=100&page={page}"
            )
            items = response[key] if key else response
            if not isinstance(items, list):
                raise DevBridgeError("Invalid GitHub paginated response")
            result.extend(items)
            if len(items) < 100:
                return result
        raise DevBridgeError("GitHub pagination limit reached; refusing incomplete evidence")

    @staticmethod
    def _number(number: int) -> int:
        if number < 1:
            raise DevBridgeError("GitHub issue/PR number must be positive")
        return number

    @staticmethod
    def _sha(sha: str) -> str:
        if not REVISION.fullmatch(sha):
            raise DevBridgeError("A full commit SHA is required")
        return sha

    def repository_info(self) -> dict:
        return self._request("GET", "")

    def issue(self, number: int) -> dict:
        value = self._request("GET", f"/issues/{self._number(number)}")
        if value.get("pull_request"):
            raise DevBridgeError("Expected an Issue, received a Pull Request")
        return value

    def link_issue(self, project, task_id: str, number: int) -> dict:
        from devbridge.cycles import IntegrationCycleManager
        from devbridge.tasks import TaskManager

        TaskManager(project).get(task_id)
        issue = self.issue(number)
        link = {
            "task_id": task_id,
            "repository": self.repository,
            "issue": number,
            "url": issue["html_url"],
        }
        with project.storage.transaction():
            IntegrationCycleManager(project).require_writable()
            project.storage.write(f".devbridge/github/issues/{task_id}.json", link)
        return link

    def prepare_pull_request(
        self, task, head: str, base: str = "main", issue: int | None = None
    ) -> dict:
        from devbridge.version_control import GitAdapter

        if not task.assignee or head != GitAdapter.task_branch(task.assignee, task.id):
            raise DevBridgeError("PR head must identify the assigned member and task")
        if not base or base.startswith("-") or any(c in base for c in "\x00\n\r"):
            raise DevBridgeError("Invalid base branch")
        body = f"DevBridge task: {task.id}\n\n{task.description}\n\n" + "\n".join(
            f"- {criterion}" for criterion in task.completion_criteria
        )
        if issue is not None:
            body += f"\n\nCloses #{self._number(issue)}"
        return {
            "title": f"[{task.id}] {task.title}",
            "body": body,
            "head": head,
            "base": base,
            "draft": True,
        }

    def create_pull_request(self, prepared: dict) -> dict:
        # No merge endpoint is exposed. This method is called only by an explicit CLI action.
        allowed = {"title", "body", "head", "base", "draft"}
        if set(prepared) != allowed or prepared["draft"] is not True:
            raise DevBridgeError("Expected an exactly prepared draft Pull Request")
        return self._request("POST", "/pulls", prepared)

    def checks(self, sha: str) -> dict:
        sha = self._sha(sha)
        runs = self._pages(f"/commits/{sha}/check-runs?filter=latest", "check_runs")
        statuses = self._pages(f"/commits/{sha}/statuses")
        latest = {}
        for status in statuses:
            latest.setdefault(status["context"], status)
        return {"sha": sha, "check_runs": runs, "statuses": list(latest.values())}

    def reviews(self, number: int) -> list[dict]:
        return self._pages(f"/pulls/{self._number(number)}/reviews")

    def merge_permission(
        self,
        number: int,
        expected_sha: str,
        *,
        required_checks: list[str],
        required_reviewers: list[str],
    ) -> dict:
        """Conservative advisory gate, never a replacement for GitHub branch protection."""
        expected_sha = self._sha(expected_sha)
        path = f"/pulls/{self._number(number)}"
        pull = self._request("GET", path)
        checks, reviews = self.checks(expected_sha), self.reviews(number)
        permissions = self.repository_info().get("permissions", {})
        issues, outcomes, latest = [], {}, {}
        if not any(permissions.get(name) is True for name in ("push", "maintain", "admin")):
            issues.append("Authenticated actor has no repository merge permission")
        for check in checks["check_runs"]:
            outcomes.setdefault(check["name"], []).append(
                check.get("head_sha") == expected_sha
                and check.get("status") == "completed"
                and check.get("conclusion") == "success"
            )
        for status in checks["statuses"]:
            outcomes.setdefault(status["context"], []).append(
                status.get("sha") == expected_sha and status["state"] == "success"
            )
        successful = {name for name, values in outcomes.items() if all(values)}
        for review in reviews:
            if review["state"] in {"APPROVED", "CHANGES_REQUESTED", "DISMISSED"}:
                latest[review["user"]["login"].casefold()] = review
        author = pull["user"]["login"].casefold()
        approved = {
            login
            for login, r in latest.items()
            if r["state"] == "APPROVED"
            and r["commit_id"] == expected_sha
            and login != author
            and r["user"].get("type") == "User"
        }
        if not required_checks or set(required_checks) - successful:
            issues.append("Required checks are missing, pending or unsuccessful")
        if not required_reviewers or {r.casefold() for r in required_reviewers} - approved:
            issues.append("Required reviewers have not approved this exact SHA")
        if any(r["state"] == "CHANGES_REQUESTED" for r in latest.values()):
            issues.append("Changes requested by a reviewer")
        if (
            pull.get("head", {}).get("sha") != expected_sha
            or pull.get("state") != "open"
            or pull.get("draft")
            or pull.get("mergeable") is not True
            or pull.get("mergeable_state") != "clean"
        ):
            issues.append("PR is stale, draft, closed, conflicting or blocked by GitHub")
        if self._request("GET", path).get("head", {}).get("sha") != expected_sha:
            issues.append("PR head changed while collecting evidence")
        return {
            "allowed": not issues,
            "sha": expected_sha,
            "issues": issues,
            "advisory": True,
            "automatic_merge": False,
        }
