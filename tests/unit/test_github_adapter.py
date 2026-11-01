from copy import deepcopy
from urllib.error import HTTPError, URLError

import pytest

from devbridge.errors import DevBridgeError
from devbridge.integration.github import GitHubAdapter
from devbridge.tasks import TaskManager

SHA = "a" * 40


def test_no_token_or_no_opt_in_never_uses_network(monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    adapter = GitHubAdapter("owner/repo", network=True)
    assert not adapter.enabled
    with pytest.raises(DevBridgeError, match="disabled"):
        adapter.repository_info()
    monkeypatch.setenv("GITHUB_TOKEN", "test-only-value")
    assert not GitHubAdapter("owner/repo").enabled
    assert "test-only-value" not in str(adapter.state())


def test_offline_pr_preparation(project):
    task = TaskManager(project).claim("T-A", "A")
    adapter = GitHubAdapter("owner/repo")
    prepared = adapter.prepare_pull_request(task, "devbridge/A/T-A", issue=42)
    assert prepared["draft"] is True
    assert prepared["base"] == "main"
    assert "Closes #42" in prepared["body"]
    with pytest.raises(DevBridgeError, match="disabled"):
        adapter.create_pull_request(prepared)
    with pytest.raises(DevBridgeError):
        adapter.prepare_pull_request(task, "devbridge/B/T-B")


def test_issue_link_and_explicit_draft_creation(project):
    requests = []

    def transport(method, path, payload):
        requests.append((method, path, payload))
        if path == "/issues/42":
            return {"html_url": "https://github.com/owner/repo/issues/42"}
        if path == "":
            return {"private": True}
        return {"number": 7, "draft": True}

    adapter = GitHubAdapter(
        "owner/repo", token="test-only-value", network=True, transport=transport
    )
    assert adapter.repository_info()["private"]
    link = adapter.link_issue(project, "T-A", 42)
    assert project.storage.read(".devbridge/github/issues/T-A.json") == link
    task = TaskManager(project).claim("T-A", "A")
    prepared = adapter.prepare_pull_request(task, "devbridge/A/T-A")
    assert adapter.create_pull_request(prepared)["number"] == 7
    assert requests[-1] == ("POST", "/pulls", prepared)
    assert not hasattr(adapter, "merge")


def evidence():
    return {
        "pull": {
            "state": "open",
            "draft": False,
            "head": {"sha": SHA},
            "mergeable": True,
            "mergeable_state": "clean",
            "user": {"login": "author"},
        },
        "checks": [{"name": "ci", "head_sha": SHA, "status": "completed", "conclusion": "success"}],
        "statuses": [],
        "reviews": [
            {"state": "APPROVED", "commit_id": SHA, "user": {"login": "reviewer", "type": "User"}}
        ],
    }


def gate(data, required_checks=None, required_reviewers=None, permissions=None):
    def transport(method, path, payload):
        if path == "":
            return {"permissions": {"push": True} if permissions is None else permissions}
        if "check-runs" in path:
            return {"check_runs": data["checks"]}
        if "/statuses" in path:
            return data["statuses"]
        if "/reviews" in path:
            return data["reviews"]
        return data["pull"]

    return GitHubAdapter(
        "owner/repo", network=True, token="test-only-value", transport=transport
    ).merge_permission(
        1,
        SHA,
        required_checks=["ci"] if required_checks is None else required_checks,
        required_reviewers=["reviewer"] if required_reviewers is None else required_reviewers,
    )


def test_merge_gate_binds_reviews_and_checks_to_exact_sha():
    assert gate(evidence())["allowed"]
    assert not gate(evidence(), required_checks=[])["allowed"]
    assert not gate(evidence(), required_reviewers=[])["allowed"]


def test_missing_actor_permission_blocks_merge_gate():
    result = gate(evidence(), permissions={"pull": True})
    assert not result["allowed"]
    assert any("permission" in issue for issue in result["issues"])


def test_duplicate_check_name_cannot_hide_pending_or_failure():
    data = evidence()
    data["statuses"] = [{"context": "ci", "sha": SHA, "state": "pending"}]
    assert not gate(data)["allowed"]
    data["statuses"] = []
    data["checks"].append({**data["checks"][0], "conclusion": "failure"})
    assert not gate(data)["allowed"]


def test_pr_head_race_blocks_merge_permission():
    data, reads = evidence(), 0

    def transport(method, path, payload):
        nonlocal reads
        if not path:
            return {"permissions": {"push": True}}
        if "check-runs" in path:
            return {"check_runs": data["checks"]}
        if "/statuses" in path:
            return []
        if "/reviews" in path:
            return data["reviews"]
        reads += 1
        return data["pull"] if reads == 1 else {"head": {"sha": "b" * 40}}

    adapter = GitHubAdapter(
        "owner/repo", network=True, token="test-only-value", transport=transport
    )
    result = adapter.merge_permission(
        1, SHA, required_checks=["ci"], required_reviewers=["reviewer"]
    )
    assert not result["allowed"]
    assert any("changed" in issue for issue in result["issues"])


@pytest.mark.parametrize(
    "failure",
    [
        "pending",
        "old-check",
        "old-review",
        "changes-requested",
        "dismissed",
        "head",
        "unknown",
        "draft",
        "self-review",
        "blocked",
    ],
)
def test_merge_gate_fails_closed(failure):
    data = deepcopy(evidence())
    if failure == "pending":
        data["checks"][0]["status"] = "in_progress"
    elif failure == "old-check":
        data["checks"][0]["head_sha"] = "b" * 40
    elif failure == "old-review":
        data["reviews"][0]["commit_id"] = "b" * 40
    elif failure in {"changes-requested", "dismissed"}:
        data["reviews"].append({**data["reviews"][0], "state": failure.upper().replace("-", "_")})
    elif failure == "head":
        data["pull"]["head"]["sha"] = "b" * 40
    elif failure == "unknown":
        data["pull"]["mergeable"] = None
    elif failure == "draft":
        data["pull"]["draft"] = True
    elif failure == "self-review":
        data["pull"]["user"]["login"] = "reviewer"
    else:
        data["pull"]["mergeable_state"] = "blocked"
    assert not gate(data)["allowed"]


def test_review_and_checks_pagination():
    paths = []

    def transport(method, path, payload):
        paths.append(path)
        return [{"id": 1}] * 100 if path.endswith("&page=1") else [{"id": 2}]

    adapter = GitHubAdapter(
        "owner/repo", network=True, token="test-only-value", transport=transport
    )
    assert len(adapter.reviews(1)) == 101
    assert len(paths) == 2


@pytest.mark.parametrize(
    "error", [HTTPError("https://api.github.com", 403, "restricted", {}, None), URLError("offline")]
)
def test_network_errors_do_not_expose_token(error, monkeypatch):
    class Opener:
        def open(self, *args, **kwargs):
            raise error

    monkeypatch.setattr("devbridge.integration.github.build_opener", lambda *args: Opener())
    with pytest.raises(DevBridgeError) as failure:
        GitHubAdapter("owner/repo", network=True, token="test-only-value").repository_info()
    assert "test-only-value" not in str(failure.value)


@pytest.mark.parametrize(
    "repository", ["https://github.com/owner/repo", "owner/../repo", "owner/repo?token=secret"]
)
def test_repository_validation(repository):
    with pytest.raises(DevBridgeError):
        GitHubAdapter(repository)
