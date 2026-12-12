"""Offline cache, isolation, source proof and document-memory regressions."""

import copy
import json
import re
import socket
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import httpx
import pytest
from genealogy_extraction.core import ExtractionRequest, ExtractionResult
from genealogy_extraction.hybrid.context_memory import select_context, select_verified_context
from genealogy_extraction.hybrid.hybrid_adaptive import AdaptiveHybridExtractor
from genealogy_extraction.hybrid.hybrid_extractor import HybridQwenExtractor
from genealogy_extraction.hybrid.hybrid_reuse import HybridReuseSettings, digest
from genealogy_extraction.hybrid.hybrid_v3 import HybridV3Extractor
from genealogy_extraction.qwen import QwenClient, QwenContextExceeded, QwenSettings, QwenUnavailable


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Hybrid tests must not use the network")

    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)


def source(text="Иванов выступил на собрании.", *, page=1, **changes):
    return ExtractionRequest.model_validate(
        {
            "document_id": "doc",
            "source_id": "archive",
            "page_id": f"page-{page}",
            "input_version_id": f"text-{page}",
            "document_type": "newspaper",
            "page_number": page,
            "text": text,
            **changes,
        }
    )


def record_reply(payload):
    text = "\n".join(payload.get("segments", []))
    names = list(re.finditer(r"\b(?:Иванов|Петров|Сидоров|Кузнецов)\b", text))
    return {
        "mentions": [
            {"id": f"m{i}", "name": name[0], "quote": name[0]} for i, name in enumerate(names)
        ],
        "facts": [],
    }


class Client:
    def __init__(self, respond=None, **settings):
        self.settings = QwenSettings(context_tokens=4096, max_tokens=2048, **settings)
        self.calls = []
        self.respond = respond

    def complete(self, instruction, payload, response_type):
        self.calls.append((instruction, copy.deepcopy(payload)))
        if self.respond:
            result = self.respond(instruction, payload)
        elif "records" in payload:
            result = {
                "records": [
                    {"record_id": record["record_id"], **record_reply(record)}
                    for record in payload["records"]
                ]
            }
        else:
            result = record_reply(payload)
        return response_type.model_validate(result)


def config(tmp_path, **changes):
    return HybridReuseSettings(
        cache_enabled=True,
        cache_root=tmp_path / "cache",
        model_revision="weights-sha256:test-1",
        **changes,
    )


def extractor(client, reuse, cls=AdaptiveHybridExtractor, **kwargs):
    return cls(client, reuse=reuse, max_reviews=0, **kwargs)


@pytest.mark.parametrize("cls", [HybridQwenExtractor, HybridV3Extractor, AdaptiveHybridExtractor])
def test_persistent_hit_on_new_extractor_revalidates_source(tmp_path, cls):
    client = Client()
    reuse = config(tmp_path)
    first = extractor(client, reuse, cls).extract(source(), user_id="alice")
    count = len(client.calls)
    second = extractor(client, reuse, cls).extract(source(), user_id="alice")
    assert len(client.calls) == count == 1
    assert first.mentions == second.mentions
    assert first.facts == second.facts
    assert ExtractionResult.model_validate_json(second.model_dump_json()) == second
    assert any("hits=1" in note for note in second.limitations)
    assert list((tmp_path / "cache").rglob("*.json"))


def test_batch_cache_replays_independent_record_proofs(tmp_path):
    client = Client()
    request = source(
        "\n\n".join(
            [
                "Иванов выступил на собрании.",
                "Петров рассказал о работе.",
                "Сидоров получил письмо.",
                "Кузнецов принёс книги.",
            ]
        )
    )
    ext = extractor(client, config(tmp_path), HybridV3Extractor)
    first = ext.extract(request, user_id="alice")
    count = len(client.calls)
    assert any("records" in payload for _, payload in client.calls)
    second = ext.extract(request, user_id="alice")
    assert len(client.calls) == count
    assert len(first.mentions) == len(second.mentions) == 4
    assert first.records == second.records


@pytest.mark.parametrize(
    "changes",
    [
        {"text": "Петров выступил на собрании."},
        {"input_version_id": "corrected"},
        {"page_id": "another-page"},
        {"document_id": "another-doc"},
        {"source_id": "another-archive"},
        {"page_number": 2},
        {"document_type": "other"},
        {"structure": {}},
    ],
)
def test_source_and_metadata_changes_exclude_old_cache(tmp_path, changes):
    client = Client()
    ext = extractor(client, config(tmp_path))
    ext.extract(source(), user_id="alice")
    before = len(client.calls)
    result = ext.extract(source(**changes), user_id="alice")
    if "structure" in changes:
        # Invalid structure is now withheld instead of triggering inference.
        assert not result.mentions and result.records[0].uncertain
    else:
        assert len(client.calls) > before


@pytest.mark.parametrize(
    "field,value",
    [
        ("temperature", 0.4),
        ("max_tokens", 1900),
        ("model", "other-model"),
    ],
)
def test_generation_settings_invalidate_cache(tmp_path, field, value):
    reuse = config(tmp_path)
    extractor(Client(), reuse).extract(source(), user_id="alice")
    client = Client(**({field: value} if field != "max_tokens" else {}))
    if field == "max_tokens":
        client.settings = client.settings.model_copy(update={field: value})
    extractor(client, reuse).extract(source(), user_id="alice")
    assert client.calls


def test_weights_prompt_verifier_and_processing_configuration_invalidate(tmp_path, monkeypatch):
    import genealogy_extraction.qwen_extraction as qwen
    from genealogy_extraction.hybrid import hybrid_reuse

    client = Client()
    reuse = config(tmp_path)
    extractor(client, reuse).extract(source(), user_id="alice")
    count = len(client.calls)
    extractor(client, reuse.model_copy(update={"model_revision": "new-weights"})).extract(
        source(), user_id="alice"
    )
    assert len(client.calls) == count + 1
    monkeypatch.setattr(qwen, "EXTRACTION_PROMPT", qwen.EXTRACTION_PROMPT + "\nНовая редакция.")
    extractor(client, reuse).extract(source(), user_id="alice")
    assert len(client.calls) == count + 2
    monkeypatch.setattr(hybrid_reuse, "implementation_digest", lambda: "new-verifier")
    extractor(client, reuse).extract(source(), user_id="alice")
    assert len(client.calls) == count + 3
    extractor(client, reuse, min_batch_chars=2000).extract(source(), user_id="alice")
    assert len(client.calls) == count + 4


def test_accounts_never_share_cache(tmp_path):
    client = Client()
    ext = extractor(client, config(tmp_path))
    ext.extract(source(), user_id="alice")
    ext.extract(source(), user_id="bob")
    assert len(client.calls) == 2
    ext.extract(source(), user_id="alice")
    assert len(client.calls) == 2
    assert len(list((tmp_path / "cache").iterdir())) == 2


def test_disabled_features_do_not_read_or_write_cache(tmp_path):
    client = Client()
    ext = extractor(client, HybridReuseSettings(cache_root=tmp_path / "unused"))
    ext.extract(source())
    ext.extract(source())
    assert len(client.calls) == 2
    assert not (tmp_path / "unused").exists()


def test_configuration_is_explicit_and_from_environment(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="model_revision"):
        HybridReuseSettings(memory_enabled=True)
    with pytest.raises(ValueError, match="cache_root"):
        HybridReuseSettings(cache_enabled=True, model_revision="v1")
    for key, value in {
        "CACHE_ENABLED": "true",
        "MEMORY_ENABLED": "false",
        "CACHE_ROOT": str(tmp_path),
        "MODEL_REVISION": "v1",
    }.items():
        monkeypatch.setenv("ISTOKI_HYBRID_" + key, value)
    settings = HybridReuseSettings.from_env()
    assert settings.cache_enabled and not settings.memory_enabled
    assert settings.cache_root == tmp_path
    client = Client()
    with pytest.raises(ValueError, match="user_id"):
        extractor(client, settings).extract(source())
    assert not client.calls


def test_corrupt_cache_is_a_miss(tmp_path):
    client = Client()
    ext = extractor(client, config(tmp_path))
    ext.extract(source(), user_id="alice")
    (path,) = (tmp_path / "cache").rglob("*.json")
    path.write_text("{broken", encoding="utf-8")
    ext.extract(source(), user_id="alice")
    assert len(client.calls) == 2
    json.loads(path.read_text(encoding="utf-8"))


def test_cache_hits_cannot_bypass_source_verifier(tmp_path):
    client = Client()
    ext = extractor(client, config(tmp_path))
    ext.extract(source("Родился Иванов 1860 года."), user_id="alice")
    (path,) = (tmp_path / "cache").rglob("*.json")
    entry = json.loads(path.read_text(encoding="utf-8"))
    entry["response"]["mentions"][0].update(name="Петров", quote="Петров")
    entry["sha256"] = digest(entry["response"])
    path.write_text(json.dumps(entry), encoding="utf-8")
    result = ext.extract(source("Родился Иванов 1860 года."), user_id="alice")
    assert [m.original_text for m in result.mentions] == ["Иванов"]
    assert len(client.calls) == 2  # A repair, following rejection of the forged cache hit.
    assert not path.exists()


def test_rejected_response_and_outage_are_not_cached(tmp_path):
    def invalid(_instruction, _payload):
        return {"mentions": [{"id": "m1", "name": "Петров", "quote": "Петров"}], "facts": []}

    client = Client(invalid)
    ext = extractor(client, config(tmp_path))
    for _ in range(2):
        with pytest.raises(ValueError):
            ext.extract(source(), user_id="alice")
    assert len(client.calls) == 4  # Primary and repair are both rejected on each run.
    assert not list((tmp_path / "cache").rglob("*.json"))
    client.respond = lambda *_: (_ for _ in ()).throw(QwenUnavailable("offline fixture"))
    with pytest.raises(QwenUnavailable):
        ext.extract(source(), user_id="alice")
    assert ext.client is client and ext._reuse_session is None
    assert not ext._batch_plan and not ext._batch_ready


def test_memory_rebuilt_from_cache_and_shared_only_inside_document(tmp_path):
    client = Client()
    reuse = config(tmp_path, memory_enabled=True)
    ext = extractor(client, reuse)
    pages = [source(), source("Иванов получил письмо.", page=2)]
    result = ext.extract_document(reversed(pages), user_id="alice")
    assert [r.request.page_number for r in result] == [1, 2]
    assert "context_memory" not in client.calls[0][1]
    assert client.calls[1][1]["context_memory"] == [{"category": "people", "value": "Иванов"}]
    count = len(client.calls)
    ext.extract_document(pages, user_id="alice")
    assert len(client.calls) == count
    assert ext._reuse_session is None
    ext.extract(pages[1], user_id="alice")
    assert "context_memory" not in client.calls[-1][1]
    ext.extract_document(pages, user_id="bob")
    assert "context_memory" not in client.calls[-2][1]
    ext.extract(pages[1].model_copy(update={"document_id": "other-doc"}), user_id="alice")
    assert "context_memory" not in client.calls[-1][1]


def test_full_document_snapshot_invalidates_on_any_page_change(tmp_path):
    client = Client()
    ext = extractor(client, config(tmp_path, memory_enabled=True))
    pages = [source(), source("Иванов получил письмо.", page=2)]
    ext.extract_document(pages, user_id="alice")
    pages[0] = source("Петров выступил на собрании.")
    ext.extract_document(pages, user_id="alice")
    assert len(client.calls) == 4
    assert "context_memory" not in client.calls[-1][1]


def test_memory_is_not_evidence_for_missing_names_dates_or_relations(tmp_path):
    def reply(_instruction, payload):
        response = record_reply(payload)
        if "context_memory" in payload:
            response["mentions"].append({"id": "false", "name": "Петров", "quote": "Петров"})
            response["facts"] = [
                {
                    "subject": "m0",
                    "predicate": "birth_date",
                    "value": "1 января 1900 г.",
                    "quote": "Иванов родился 1 января 1900 г.",
                    "related": None,
                },
                {
                    "subject": "m0",
                    "predicate": "father",
                    "value": "Петров",
                    "quote": "Отец Иванова Петров",
                    "related": "false",
                },
            ]
        return response

    client = Client(reply)
    ext = extractor(client, config(tmp_path, memory_enabled=True))
    results = ext.extract_document(
        [
            source("Иванов родился 1 января 1900 г. Его отец Петров."),
            source("Иванов выступил на собрании.", page=2),
        ],
        user_id="alice",
    )
    assert any("context_memory" in payload for _, payload in client.calls)
    assert [m.original_text for m in results[1].mentions] == ["Иванов"]
    assert not results[1].facts
    assert "qwen_unresolved_output" in results[1].records[0].issues


def test_memory_only_and_context_budget_fallback(tmp_path):
    def reply(_instruction, payload):
        if "context_memory" in payload:
            raise QwenContextExceeded("memory exceeds test budget")
        return record_reply(payload)

    client = Client(reply)
    reuse = HybridReuseSettings(
        memory_enabled=True, model_revision="v1", cache_root=tmp_path / "unused"
    )
    ext = extractor(client, reuse)
    result = ext.extract_document(
        [source(), source("Иванов получил письмо.", page=2)], user_id="alice"
    )
    assert len(client.calls) == 3
    assert "context_memory" not in client.calls[-1][1]
    assert result[1].mentions and "memory_budget_fallbacks=1" in " ".join(result[1].limitations)
    assert not (tmp_path / "unused").exists()


def test_snapshot_validation_and_safe_hashed_paths(tmp_path):
    ext = extractor(Client(), config(tmp_path))
    with pytest.raises(ValueError, match="one document"):
        ext.extract_document([source(), source(page=2, document_id="other")], user_id="a")
    with pytest.raises(ValueError, match="unique page numbers"):
        ext.extract_document([source(), source(page_id="other")], user_id="a")
    ext.extract(source(), user_id="../../alice/..\\other")
    assert all(re.fullmatch("[0-9a-f]{64}", p.stem) for p in (tmp_path / "cache").rglob("*.json"))
    assert not (tmp_path / "other").exists()


def test_original_context_ranking_is_reused(tmp_path):
    previous = [
        {"category": "people", "value": "Иванов"},
        {"category": "events", "value": "Петров"},
    ]
    (tmp_path / "chunk_0001.json").write_text(
        json.dumps({"chunk": 1, "verified": previous}), encoding="utf-8"
    )
    assert select_context(tmp_path, 2, "Иванов выступил") == select_verified_context(
        previous, "Иванов выступил"
    )


def test_cached_relationship_retains_quotes_dependencies_and_proposed_status(tmp_path):
    text = "Пётръ сынъ Иванъ"

    def reply(_instruction, _payload):
        return {
            "mentions": [
                {"id": "child", "name": "Пётръ", "quote": "Пётръ"},
                {"id": "parent", "name": "Иванъ", "quote": "Иванъ"},
            ],
            "facts": [
                {
                    "subject": "child",
                    "predicate": "parent",
                    "value": "Иванъ",
                    "quote": text,
                    "related": "parent",
                }
            ],
        }

    client = Client(reply)
    ext = extractor(client, config(tmp_path))
    request = source(text, document_type="other")
    first = ext.extract(request, user_id="alice")
    second = ext.extract(request, user_id="alice")
    assert len(client.calls) == 1
    assert len(first.facts) == 1 and first.facts == second.facts
    (fact,) = second.facts
    assert fact.status == "proposed" and fact.source_refs[0].quote == text
    assert fact.depends_on_ids == [request.input_version_id, *[m.id for m in second.mentions]]


def test_valid_reviewer_is_cached_without_bypassing_review_logic(tmp_path):
    def reply(instruction, payload):
        return (
            record_reply(payload)
            if "Дополнительная независимая проверка" in instruction
            else {"mentions": [], "facts": []}
        )

    client = Client(reply)
    ext = AdaptiveHybridExtractor(client, reuse=config(tmp_path), max_reviews=1)
    first = ext.extract(source("Иван Петрович Сидоров родился 1860 года."), user_id="alice")
    second = ext.extract(source("Иван Петрович Сидоров родился 1860 года."), user_id="alice")
    assert len(client.calls) == 2  # Primary and reviewer only on the first run.
    assert len(second.mentions) == 1 and first.mentions == second.mentions
    assert ext.review_calls == 0  # Cache hit is re-resolved without a physical request.


def test_cache_write_failure_keeps_verified_extraction(tmp_path, monkeypatch):
    from genealogy_ocr.local import LocalStorage

    def unavailable(*_args, **_kwargs):
        raise OSError("test disk unavailable")

    monkeypatch.setattr(LocalStorage, "write", unavailable)
    result = extractor(Client(), config(tmp_path)).extract(source(), user_id="alice")
    assert result.mentions
    assert "storage_errors=1" in " ".join(result.limitations)


def test_reentrant_request_cannot_enter_another_user_or_document_session(tmp_path):
    client = Client()
    ext = extractor(client, config(tmp_path, memory_enabled=True))
    request = source()
    with ext._reuse_context([request], "alice"):
        session = ext._reuse_session
        for forbidden, user in [(source(document_id="other"), "alice"), (request, "bob")]:
            with pytest.raises(ValueError, match="bound user/document"):
                ext.extract(forbidden, user_id=user)
        session.memory.append({"category": "people", "value": "Иванов"})
    assert not session.memory and not session.request_keys
    assert session.request is None and ext._reuse_session is None and ext.client is client
    assert not client.calls


def test_memory_is_used_between_units_of_one_page(tmp_path):
    client = Client()
    ext = extractor(client, config(tmp_path, memory_enabled=True), HybridQwenExtractor)
    result = ext.extract(
        source("Иванов выступил на собрании.\n\nИванов получил письмо."), user_id="alice"
    )
    assert len(result.mentions) == 2 and len(client.calls) == 2
    assert "context_memory" not in client.calls[0][1]
    assert client.calls[1][1]["context_memory"] == [{"category": "people", "value": "Иванов"}]


def test_real_qwen_client_cache_hit_makes_no_http_requests(tmp_path):
    paths = []

    def transport(request):
        paths.append(request.url.path)
        if request.url.path == "/apply-template":
            return httpx.Response(200, json={"prompt": "test prompt"})
        if request.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": [1, 2, 3]})
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "content": json.dumps(record_reply({"segments": [source().text]})),
                        },
                    }
                ]
            },
        )

    client = QwenClient(
        QwenSettings(url="http://test.invalid:8080"), transport=httpx.MockTransport(transport)
    )
    ext = extractor(client, config(tmp_path))
    first = ext.extract(source(), user_id="alice")
    second = ext.extract(source(), user_id="alice")
    assert first.mentions == second.mentions
    assert paths == ["/apply-template", "/tokenize", "/v1/chat/completions"]


def test_partially_invalid_batch_is_not_cached_but_valid_fallback_is(tmp_path):
    def reply(_instruction, payload):
        if "records" not in payload:
            return record_reply(payload)
        records = [
            {"record_id": record["record_id"], **record_reply(record)}
            for record in payload["records"]
        ]
        records[0]["mentions"] = [{"id": "m0", "name": "Петров", "quote": "Петров"}]
        return {"records": records}

    client = Client(reply)
    ext = extractor(client, config(tmp_path), HybridV3Extractor)
    request = source("Иванов выступил на собрании.\n\nПетров рассказал о работе.")
    first = ext.extract(request, user_id="alice")
    second = ext.extract(request, user_id="alice")
    assert first.mentions == second.mentions and len(second.mentions) == 2
    assert len(client.calls) == 3
    assert sum("records" in payload for _, payload in client.calls) == 2


def test_concurrent_accounts_on_one_instance_have_separate_memory(tmp_path):
    entered, release = Event(), Event()

    def reply(_instruction, payload):
        if payload["segments"][0].startswith("Первый"):
            entered.set()
            assert release.wait(5)
        return record_reply(payload)

    client = Client(reply)
    ext = extractor(client, config(tmp_path, memory_enabled=True))
    with ThreadPoolExecutor(max_workers=2) as pool:
        alice = pool.submit(
            ext.extract_document,
            [
                source("Первый Иванов выступил."),
                source("Иванов получил письмо.", page=2),
            ],
            user_id="alice",
        )
        assert entered.wait(5)
        bob = pool.submit(
            ext.extract_document,
            [
                source("Второй Иванов выступил.", document_id="bob-doc"),
                source("Иванов получил письмо.", page=2, document_id="bob-doc"),
            ],
            user_id="bob",
        )
        release.set()
        assert alice.result(timeout=10)[0].mentions
        assert bob.result(timeout=10)[0].mentions
    assert len(client.calls) == 4
    assert ["context_memory" in payload for _, payload in client.calls] == [
        False,
        True,
        False,
        True,
    ]
    assert ext._reuse_session is None
