# Состав публикации DevBridge 0.3.0

Локальное состояние, зависимости и сборки исключены. Полный список с SHA-256: publication-manifest-0.3.0.json.

```text
GenealogicalProject/
├── .gitattributes
├── .github/
│   ├── CODEOWNERS
│   └── workflows/
│       └── ci.yml
├── .gitignore
├── AGENTS.md
├── README.md
├── docs/
│   ├── architecture.md
│   ├── commands.md
│   ├── examples/
│   │   ├── cycle-0001-0.2.0.json
│   │   ├── cycle-0001-0.2.0.md
│   │   ├── cycle-0002-0.2.0.json
│   │   ├── cycle-0002-0.2.0.md
│   │   ├── cycle-0003-0.2.0.json
│   │   ├── cycle-0003-0.2.0.md
│   │   ├── integration-success.json
│   │   ├── integration-success.md
│   │   ├── starter-migration-0.2.0.json
│   │   └── three-cycles-0.2.0.json
│   ├── file-tree.md
│   ├── github-integration.md
│   ├── integration-cycles.md
│   ├── publication-manifest-0.3.0.json
│   ├── release-0.2.0.md
│   ├── release-0.3.0.md
│   ├── test-results-0.1.0.md
│   ├── test-results-0.2.0.md
│   ├── test-results.md
│   └── usage.md
├── examples/
│   └── genealogy-service/
│       ├── AGENTS.md
│       ├── README.md
│       ├── apps/
│       │   ├── api/
│       │   │   ├── README.md
│       │   │   └── stub.py
│       │   └── web/
│       │       └── README.md
│       ├── contracts/
│       │   ├── Document.json
│       │   ├── DocumentPage.json
│       │   ├── FactAssertion.json
│       │   ├── MatchCandidate.json
│       │   ├── Person.json
│       │   ├── PersonMention.json
│       │   ├── ProcessingJob.json
│       │   ├── Relationship.json
│       │   └── Source.json
│       ├── demo.py
│       ├── devbridge.contracts.lock.json
│       ├── devbridge.yaml
│       ├── docs/
│       │   ├── architecture/
│       │   │   └── overview.md
│       │   └── requirements.md
│       ├── infra/
│       │   └── README.md
│       ├── integrations/
│       │   └── openlist/
│       │       └── README.md
│       ├── packages/
│       │   └── models/
│       │       └── README.md
│       ├── services/
│       │   ├── extraction/
│       │   │   └── README.md
│       │   ├── genealogy/
│       │   │   ├── README.md
│       │   │   └── stub.py
│       │   ├── recognition/
│       │   │   ├── README.md
│       │   │   └── stub.py
│       │   └── search/
│       │       └── README.md
│       └── tasks/
│           ├── T-A.json
│           ├── T-B.json
│           └── T-C.json
├── pyproject.toml
├── scripts/
│   ├── check_contracts.py
│   ├── simulate_cycles.py
│   └── simulate_team.py
├── src/
│   └── devbridge/
│       ├── __init__.py
│       ├── __main__.py
│       ├── agents/
│       │   └── __init__.py
│       ├── cli.py
│       ├── config.py
│       ├── contracts/
│       │   └── __init__.py
│       ├── cycles/
│       │   ├── __init__.py
│       │   └── models.py
│       ├── errors.py
│       ├── integration/
│       │   ├── __init__.py
│       │   ├── git.py
│       │   └── github.py
│       ├── project/
│       │   └── __init__.py
│       ├── storage/
│       │   ├── __init__.py
│       │   └── journal.py
│       ├── tasks/
│       │   └── __init__.py
│       ├── templates/
│       │   ├── __init__.py
│       │   └── genealogy.py
│       ├── version_control/
│       │   ├── __init__.py
│       │   └── git.py
│       └── workspace/
│           └── __init__.py
└── tests/
    ├── conftest.py
    ├── e2e/
    │   ├── test_cli.py
    │   ├── test_git_team.py
    │   ├── test_three_cycles.py
    │   └── test_three_participants.py
    ├── integration/
    │   ├── test_ci_contracts.py
    │   ├── test_cycles.py
    │   ├── test_git_cycles.py
    │   └── test_integration.py
    └── unit/
        ├── test_config_storage.py
        ├── test_contracts.py
        ├── test_git_adapter.py
        ├── test_github_adapter.py
        ├── test_tasks_context.py
        └── test_workspace.py
```
