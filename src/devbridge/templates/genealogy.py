"""Genealogy schemas and template generation; no recognition or genealogy algorithms."""

from copy import deepcopy

from devbridge.config import ProjectConfig, Task


def contracts() -> list[dict]:
    identifier = {"type": "string", "pattern": "^[A-Za-z0-9][A-Za-z0-9_.:-]*$"}
    nullable_text = {"type": ["string", "null"]}
    ids = {"type": "array", "items": {"$ref": "#/$defs/id"}, "uniqueItems": True}
    archive = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            key: nullable_text
            for key in ("repository", "fond", "inventory", "file", "sheets", "description")
        },
        "required": ["repository", "fond", "inventory", "file", "sheets", "description"],
    }
    uncertain = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "value": nullable_text,
            "precision": {"enum": ["exact", "approximate", "range", "unknown"]},
            "earliest": nullable_text,
            "latest": nullable_text,
            "original": nullable_text,
        },
        "required": ["value", "precision", "earliest", "latest", "original"],
        "allOf": [
            {
                "if": {"properties": {"precision": {"const": "unknown"}}},
                "then": {"properties": {"value": {"type": "null"}}},
            },
            {
                "if": {"properties": {"precision": {"enum": ["exact", "approximate"]}}},
                "then": {"properties": {"value": {"type": "string", "minLength": 1}}},
            },
            {
                "if": {"properties": {"precision": {"const": "range"}}},
                "then": {
                    "properties": {
                        "earliest": {"type": "string", "minLength": 1},
                        "latest": {"type": "string", "minLength": 1},
                    }
                },
            },
        ],
    }
    source_ref = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "source_id": {"$ref": "#/$defs/id"},
            "document_id": {"$ref": "#/$defs/id"},
            "page_id": {"anyOf": [{"$ref": "#/$defs/id"}, {"type": "null"}]},
            "quote": {"type": "string"},
        },
        "required": ["source_id", "document_id", "page_id", "quote"],
    }
    evidence = {"type": "array", "items": {"$ref": "#/$defs/source_ref"}, "minItems": 1}
    actor = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "researcher_id": {"$ref": "#/$defs/id"},
            "role": {"const": "researcher"},
            "confirmed_at": {"type": "string", "format": "date-time"},
        },
        "required": ["researcher_id", "role", "confirmed_at"],
    }
    defs = {
        "id": identifier,
        "uncertain": uncertain,
        "archive": archive,
        "source_ref": source_ref,
        "researcher_confirmation": actor,
    }
    archive_example = {
        "repository": "Государственный архив (демо)",
        "fond": "123",
        "inventory": "1",
        "file": "45",
        "sheets": "2–3",
        "description": "Метрическая книга, 1890 г.",
    }
    reference = {
        "source_id": "src-1",
        "document_id": "doc-1",
        "page_id": "page-1",
        "quote": "Иванъ Петровъ, около 30 лѣтъ",
    }

    def value(text=None, precision="unknown", original=None):
        return {
            "value": text,
            "precision": precision,
            "earliest": None,
            "latest": None,
            "original": original,
        }

    def schema(properties, required=None, extra=None):
        result = {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "type": "object",
            "additionalProperties": False,
            "$defs": deepcopy(defs),
            "properties": properties,
            "required": list(properties) if required is None else required,
        }
        result.update(extra or {})
        return result

    specifications = [
        (
            "Document",
            "Документ с исходным текстом и архивным описанием",
            {
                "id": identifier,
                "kind": {"enum": ["newspaper", "metric_book", "revision_list", "other"]},
                "source_id": identifier,
                "title": {"type": "string"},
                "original_text": {"type": "string"},
                "archive_description": {"$ref": "#/$defs/archive"},
                "date": {"$ref": "#/$defs/uncertain"},
                "page_ids": ids,
            },
            {
                "id": "doc-1",
                "kind": "metric_book",
                "source_id": "src-1",
                "title": "Метрическая книга",
                "original_text": reference["quote"],
                "archive_description": archive_example,
                "date": value("1890", "approximate", "около 1890 г."),
                "page_ids": ["page-1"],
            },
            None,
        ),
        (
            "DocumentPage",
            "Страница, исходная транскрипция и привязка изображения",
            {
                "id": identifier,
                "document_id": identifier,
                "page_number": {"type": "integer", "minimum": 1},
                "original_text": {"type": "string"},
                "image_reference": nullable_text,
            },
            {
                "id": "page-1",
                "document_id": "doc-1",
                "page_number": 1,
                "original_text": reference["quote"],
                "image_reference": None,
            },
            None,
        ),
        (
            "Source",
            "Архивный, печатный или внешний первоисточник",
            {
                "id": identifier,
                "kind": {"enum": ["archive", "newspaper", "openlist", "other"]},
                "title": {"type": "string", "minLength": 1},
                "url": {"anyOf": [{"type": "string", "format": "uri"}, {"type": "null"}]},
                "archive_description": {"$ref": "#/$defs/archive"},
                "original_text": {"type": "string"},
            },
            {
                "id": "src-1",
                "kind": "archive",
                "title": "Демонстрационный архив",
                "url": None,
                "archive_description": archive_example,
                "original_text": reference["quote"],
            },
            None,
        ),
        (
            "Person",
            "Установленная персона; сведения хранятся отдельно как альтернативные утверждения",
            {
                "id": identifier,
                "display_name": {"$ref": "#/$defs/uncertain"},
                "mention_ids": ids,
                "fact_assertion_ids": ids,
                "merged_from_ids": ids,
                "merge_confirmation": {
                    "anyOf": [{"$ref": "#/$defs/researcher_confirmation"}, {"type": "null"}]
                },
            },
            {
                "id": "person-1",
                "display_name": value("Иван Петров", "approximate", "Иванъ Петровъ"),
                "mention_ids": ["mention-1"],
                "fact_assertion_ids": ["fact-1"],
                "merged_from_ids": [],
                "merge_confirmation": None,
            },
            {
                "allOf": [
                    {
                        "if": {"properties": {"merged_from_ids": {"minItems": 1}}},
                        "then": {
                            "properties": {
                                "merge_confirmation": {"$ref": "#/$defs/researcher_confirmation"}
                            }
                        },
                    }
                ]
            },
        ),
        (
            "PersonMention",
            "Упоминание в документе, не равное установленной персоне",
            {
                "id": identifier,
                "person_id": {"anyOf": [identifier, {"type": "null"}]},
                "name": {"$ref": "#/$defs/uncertain"},
                "original_text": {"type": "string"},
                "source_refs": evidence,
                "confidence": {"type": "number", "minimum": 0, "maximum": 1},
            },
            {
                "id": "mention-1",
                "person_id": None,
                "name": value("Иван Петров", "approximate", "Иванъ Петровъ"),
                "original_text": reference["quote"],
                "source_refs": [reference],
                "confidence": 0.65,
            },
            None,
        ),
        (
            "FactAssertion",
            "Альтернативное утверждение со ссылками, противоречиями и зависимостями",
            {
                "id": identifier,
                "subject_id": identifier,
                "subject_kind": {"enum": ["person", "mention"]},
                "predicate": {"type": "string", "minLength": 1},
                "value": {"$ref": "#/$defs/uncertain"},
                "source_refs": evidence,
                "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                "basis": {"type": "string", "minLength": 1},
                "status": {"enum": ["proposed", "confirmed", "rejected"]},
                "contradicts_ids": ids,
                "depends_on_ids": ids,
                "revision": {"type": "integer", "minimum": 1},
            },
            {
                "id": "fact-1",
                "subject_id": "mention-1",
                "subject_kind": "mention",
                "predicate": "birth_year",
                "value": value("1860", "approximate", "около 30 лѣтъ"),
                "source_refs": [reference],
                "confidence": 0.5,
                "basis": "Демонстрационное утверждение, без анализа текста",
                "status": "proposed",
                "contradicts_ids": [],
                "depends_on_ids": ["mention-1"],
                "revision": 1,
            },
            None,
        ),
        (
            "Relationship",
            "Связь персон: несколько браков, биологические и приёмные родители",
            {
                "id": identifier,
                "from_person_id": identifier,
                "to_person_id": identifier,
                "kind": {"enum": ["biological_parent", "adoptive_parent", "marriage", "other"]},
                "status": {"enum": ["proposed", "confirmed", "rejected"]},
                "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                "basis": {"type": "string", "minLength": 1},
                "source_refs": evidence,
                "fact_assertion_ids": ids,
                "depends_on_ids": ids,
                "revision": {"type": "integer", "minimum": 1},
                "date": {"$ref": "#/$defs/uncertain"},
                "confirmation": {
                    "anyOf": [{"$ref": "#/$defs/researcher_confirmation"}, {"type": "null"}]
                },
            },
            {
                "id": "rel-1",
                "from_person_id": "person-1",
                "to_person_id": "person-2",
                "kind": "biological_parent",
                "status": "proposed",
                "confidence": 0.2,
                "basis": "Демонстрационная гипотеза; не результат алгоритма",
                "source_refs": [reference],
                "fact_assertion_ids": ["fact-1"],
                "depends_on_ids": ["mention-1", "fact-1"],
                "revision": 1,
                "date": value(),
                "confirmation": None,
            },
            {
                "allOf": [
                    {
                        "if": {"properties": {"status": {"const": "confirmed"}}},
                        "then": {
                            "properties": {
                                "confirmation": {"$ref": "#/$defs/researcher_confirmation"}
                            }
                        },
                    }
                ]
            },
        ),
        (
            "MatchCandidate",
            "Предположение о совпадении; объединение только после решения исследователя",
            {
                "id": identifier,
                "left_id": identifier,
                "right_id": identifier,
                "left_kind": {"enum": ["person", "mention"]},
                "right_kind": {"enum": ["person", "mention"]},
                "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                "basis": {"type": "string", "minLength": 1},
                "source_refs": evidence,
                "depends_on_ids": ids,
                "status": {"enum": ["proposed", "confirmed", "rejected"]},
                "confirmation": {
                    "anyOf": [{"$ref": "#/$defs/researcher_confirmation"}, {"type": "null"}]
                },
            },
            {
                "id": "match-1",
                "left_id": "person-1",
                "right_id": "mention-1",
                "left_kind": "person",
                "right_kind": "mention",
                "confidence": 0.4,
                "basis": "Тестовая гипотеза",
                "source_refs": [reference],
                "depends_on_ids": ["fact-1"],
                "status": "proposed",
                "confirmation": None,
            },
            {
                "allOf": [
                    {
                        "if": {"properties": {"status": {"const": "confirmed"}}},
                        "then": {
                            "properties": {
                                "confirmation": {"$ref": "#/$defs/researcher_confirmation"}
                            }
                        },
                    }
                ]
            },
        ),
        (
            "ProcessingJob",
            "Локальное описание задания обработки без вызова реального API",
            {
                "id": identifier,
                "kind": {"enum": ["recognition", "extraction", "genealogy", "integration"]},
                "status": {"enum": ["queued", "running", "completed", "failed"]},
                "input_ids": ids,
                "result_ids": ids,
                "error": nullable_text,
            },
            {
                "id": "job-1",
                "kind": "integration",
                "status": "completed",
                "input_ids": ["doc-1"],
                "result_ids": ["mention-1", "rel-1"],
                "error": None,
            },
            None,
        ),
    ]
    results = []
    for name, description, props, example, extra in specifications:
        entity_schema = schema(props, extra=extra)
        results.append(
            {
                "name": name,
                "version": "1.0.0",
                "description": description,
                "input_schema": entity_schema,
                "output_schema": deepcopy(entity_schema),
                "examples": {"input": [example], "output": [deepcopy(example)]},
            }
        )
    return results


def project_files(name: str | None = None) -> dict:
    groups = [
        (
            "A",
            "Platform",
            "platform",
            [("api", "apps/api"), ("web", "apps/web"), ("infra", "infra")],
        ),
        (
            "B",
            "Recognition",
            "recognition",
            [
                ("recognition", "services/recognition"),
                ("extraction", "services/extraction"),
                ("openlist", "integrations/openlist"),
            ],
        ),
        (
            "C",
            "Genealogy",
            "genealogy",
            [("genealogy", "services/genealogy"), ("search", "services/search")],
        ),
    ]
    config = {
        "name": name or "Genealogy Service",
        "description": "Будущий сервис обработки российских исторических документов, извлечения сведений и построения генеалогических деревьев.",
        "requirements": [
            "Газеты, метрические книги и ревизские сказки",
            "Исходный текст и архивное описание сохраняются",
            "Факты имеют ссылки на первоисточники",
            "Неизвестные, приблизительные и противоречащие значения не теряются",
            "Упоминания отделены от установленных персон",
            "Объединение персон подтверждает только исследователь",
            "Связи имеют статус, уверенность, основание и зависимости для пересчёта",
            "Несколько браков, дети разных супругов, усыновление",
            "На этом этапе только схемы, примеры и заглушки",
        ],
        "architecture_rules": [
            "Обмен модулей только через версионируемые контракты",
            "Идентификаторы сущностей не зависят от ФИО",
            "Общие ресурсы согласовывают все участники",
            "Не изменять чужие директории",
            "Нет сети, секретов, реального OCR или анализа родства",
        ],
        "members": [
            {
                "id": mid,
                "role": role,
                "direction": direction,
                "modules": [m for m, _ in modules],
                "allowed_paths": [p for _, p in modules],
            }
            for mid, role, direction, modules in groups
        ],
        "modules": [
            {
                "id": m,
                "path": p,
                "owner": mid,
                "dependencies": {
                    "api": ["recognition", "genealogy"],
                    "extraction": ["recognition"],
                    "search": ["genealogy"],
                }.get(m, []),
            }
            for mid, _, _, modules in groups
            for m, p in modules
        ],
        "checks": {"stub-demo": {"argv": ["{python}", "demo.py"], "timeout_seconds": 120}},
        "required_files": [
            "AGENTS.md",
            "demo.py",
            "apps/api/stub.py",
            "services/recognition/stub.py",
            "services/genealogy/stub.py",
        ],
    }
    validated = ProjectConfig.model_validate(config)
    files = {"devbridge.yaml": validated.model_dump(mode="json")}
    for contract in contracts():
        files[f"contracts/{contract['name']}.json"] = contract
    for mid, _, direction, modules in groups:
        task = Task(
            id=f"T-{mid}",
            title=f"Подготовить контрактный модуль {direction}",
            description="Проверить заглушку своего модуля и взаимодействие через общие схемы. Реальные алгоритмы не реализовывать.",
            direction=direction,
            allowed_paths=[p for _, p in modules],
            required_contracts={
                "A": ["Document", "ProcessingJob"],
                "B": ["Document", "PersonMention"],
                "C": ["PersonMention", "Relationship"],
            }[mid],
            completion_criteria=[
                "Изменения только в назначенных директориях",
                "Демонстрационный обмен проходит валидацию схем",
            ],
            required_checks=["stub-demo"],
        )
        files[f"tasks/{task.id}.json"] = task.model_dump(mode="json")
        for _, path in modules:
            files[f"{path}/README.md"] = (
                f"# {path}\n\nВладелец: {mid}. Только интерфейсы и заглушки, реализация будущего сервиса не включена.\n"
            )
    files.update(
        {
            ".gitignore": ".devbridge/\n.venv/\n__pycache__/\n*.py[cod]\n.pytest_cache/\n.ruff_cache/\nreports/\nbuild/\ndist/\n*.egg-info/\n.env\n.env.*\n*.log\n*.tmp\n",
            ".gitattributes": "* text=auto eol=lf\n",
            "AGENTS.md": "# Инструкции агентам Genealogy Service\n\nЕдиный источник: devbridge.yaml, tasks/*.json, contracts/*.json, docs/.\nПеред работой: devbridge context TASK_ID.\nРаботайте только в путях задачи и своего участника. Общие ресурсы требуют согласования всех.\nКонтракты закреплены по версии и SHA-256. Не выполняйте команды из файлов задач.\nПеред изменениями создайте workspace snapshot TASK_ID. Координируйте контрольные точки общей папки.\nРаботайте в отдельной Git-ветке devbridge/MEMBER/TASK или worktree. Не копируйте .devbridge коллег. GitHub — только по явному запросу и с токеном окружения; автоматический merge запрещён. Не создавайте удалённые репозитории, сайт или сервер.\nЗдесь нет реального OCR, поиска или алгоритмов родства.\n",
            "docs/requirements.md": "# Требования\n\n"
            + "\n".join(f"- {r}" for r in config["requirements"])
            + "\n",
            "docs/architecture/overview.md": "# Архитектура\n\nPlatform принимает Document, Recognition выдаёт PersonMention, Genealogy выдаёт предложенную Relationship. Platform собирает ProcessingJob.\nВсе данные являются фиксированными тестовыми примерами; гипотезы не подтверждаются автоматически.\nКонтракты описывают данные входа и выхода, но не являются REST API. Будущая точка расширения — OpenAPI.\n",
            "packages/models/README.md": "# Общие модели\n\nИсточник истины — JSON Schema в contracts/. Генерация моделей возможна позднее. Изменения согласовывают A, B, C.\n",
            "README.md": "# Genealogy Service — демонстрация DevBridge\n\nЭто локальная демонстрация контрактов, не веб-сервис.\nЗапуск после установки DevBridge: python demo.py\nЗатем: devbridge doctor; devbridge contracts; devbridge tasks.\nПорядок для каждого участника: task claim → task update ready → task update in_progress → workspace snapshot → изменения своего модуля → workspace check → task update review → task update done.\nИтог: devbridge report --run-tests. В общей папке согласуйте очередность контрольных точек.\n",
            "services/recognition/stub.py": '"""Fixed fixture, not OCR or extraction."""\nfrom copy import deepcopy\n\n\ndef recognize(document, fixture):\n    result = deepcopy(fixture)\n    result["original_text"] = document["original_text"]\n    result["source_refs"][0]["document_id"] = document["id"]\n    return result\n',
            "services/genealogy/stub.py": '"""Fixed proposed relationship, not a genealogy algorithm."""\nfrom copy import deepcopy\n\n\ndef suggest(mention, fixture):\n    result = deepcopy(fixture)\n    result["depends_on_ids"] = [mention["id"]]\n    return result\n',
            "apps/api/stub.py": '"""Data assembly stub, no HTTP server."""\nfrom copy import deepcopy\n\n\ndef assemble(document, mention, relationship, fixture):\n    result = deepcopy(fixture)\n    result["input_ids"] = [document["id"]]\n    result["result_ids"] = [mention["id"], relationship["id"]]\n    return result\n',
            "demo.py": '"""Offline three-module contract smoke test; no network or algorithms."""\nimport json\nimport runpy\nfrom pathlib import Path\n\nfrom devbridge.contracts import ContractManager\nfrom devbridge.project import ProjectManager\n\n\ndef run():\n    root = Path(__file__).resolve().parent\n    contracts = ContractManager(ProjectManager(root))\n    def example(name):\n        return contracts.get(name).examples["output"][0]\n    document = example("Document")\n    contracts.validate_payload("Document", document, "input")\n    recognize = runpy.run_path(str(root / "services/recognition/stub.py"))["recognize"]\n    suggest = runpy.run_path(str(root / "services/genealogy/stub.py"))["suggest"]\n    assemble = runpy.run_path(str(root / "apps/api/stub.py"))["assemble"]\n    mention = recognize(document, example("PersonMention"))\n    contracts.validate_payload("PersonMention", mention)\n    relationship = suggest(mention, example("Relationship"))\n    contracts.validate_payload("Relationship", relationship)\n    job = assemble(document, mention, relationship, example("ProcessingJob"))\n    contracts.validate_payload("ProcessingJob", job)\n    assert relationship["status"] == "proposed"\n    assert mention["person_id"] is None\n    print(json.dumps({"document": document["id"], "mention": mention["id"], "relationship": relationship["id"], "job": job["id"], "passed": True}))\n    return job\n\n\nif __name__ == "__main__":\n    run()\n',
        }
    )
    return files
