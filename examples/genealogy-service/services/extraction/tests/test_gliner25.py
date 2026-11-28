import re
from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from genealogy_extraction.core import BaselineExtractor, ExtractionRequest, ExtractionResult
from genealogy_extraction.experimental_result import GLiNERExtractionResult
from genealogy_extraction.providers import create_extractor

if find_spec("natasha") is not None:
    from genealogy_extraction.benchmark import evaluate, load_cases
    from genealogy_extraction.gliner25 import GLiNERExtractor, GLiNERSettings, cuda_device, windows

pytestmark = pytest.mark.skipif(
    find_spec("natasha") is None, reason="Install the optional legacy extraction extra"
)


class Boundary:
    device = "cpu"
    fallback_reason = None

    def __init__(self, predict):
        self.predict = predict


def candidate(text, literal, confidence=0.9):
    start = text.index(literal)
    return dict(text=literal, start=start, end=start + len(literal), confidence=confidence)


def request(text):
    return ExtractionRequest(
        document_id="doc", page_id="page", source_id="source", input_version_id="text-v1", text=text
    )


def test_proposed_facts_are_grounded_in_original_text():
    text = (
        "Іоаннъ Петровъ Дятловъ родился около 1871 года. "
        "Отецъ Петръ Ивановъ Дятловъ.\nКрёстный Фролъ Карповъ.\n"
        "Ф.60 оп.4 д.421 л.629об; село Козловка"
    )
    subject = "Іоаннъ Петровъ Дятловъ"
    father = "Петръ Ивановъ Дятловъ"
    godparent = "Фролъ Карповъ"

    def predict(chunk, _):
        head = candidate(chunk, subject)
        return {
            "entities": {
                "person": [
                    head,
                    candidate(chunk, father),
                    {"start": 0, "end": 6, "text": "Иван", "confidence": 0.99},
                ],
                "given_name": [candidate(chunk, "Іоаннъ")],
                "patronymic": [candidate(chunk, "Петровъ")],
                "godparent": [candidate(chunk, godparent)],
                "place": [candidate(chunk, "село Козловка")],
                "archive_reference": [candidate(chunk, "Ф.60 оп.4 д.421 л.629об")],
            },
            "relation_extraction": {
                "birth_date": [{"head": head, "tail": candidate(chunk, "1871")}],
                "father": [{"head": head, "tail": candidate(chunk, father)}],
                "spouse": [{"head": head, "tail": candidate(chunk, godparent)}],
            },
        }

    result = GLiNERExtractor(model=Boundary(predict)).extract(request(text))
    assert GLiNERExtractionResult.model_validate_json(result.model_dump_json()) == result
    with pytest.raises(ValueError):
        ExtractionResult.model_validate_json(result.model_dump_json())
    mentions = {m.original_text: m.id for m in result.mentions}
    assert set(mentions) == {subject, father, godparent}
    assert all(m.person_id is None for m in result.mentions)
    facts = {fact.predicate: fact for fact in result.facts}
    assert set(facts) == {"birth_date", "given_name", "patronymic", "father", "record_role"}
    assert facts["birth_date"].value.value == "1871"
    assert facts["birth_date"].value.precision == "approximate"
    assert facts["birth_date"].value.original == "около 1871 года"
    assert facts["father"].value.value == father
    assert facts["father"].depends_on_ids == [mentions[subject], "text-v1", mentions[father]]
    assert facts["record_role"].subject_id == mentions[godparent]
    assert facts["record_role"].value.value == "godparent"

    output = [*result.mentions, *result.facts]
    spans = {s.entity_id: s for s in result.spans}
    assert {item.kind for item in result.evidence} == {"place", "archive_reference"}
    assert all(item.status == "proposed" for item in [*result.facts, *result.evidence])
    for item in output:
        span = spans[item.id]
        assert item.source_refs[0].quote == text[span.start : span.end]
    for item in result.evidence:
        assert item.source_refs[0].quote == text[item.start : item.end]


def test_negated_date_and_unanchored_edge_are_not_emitted():
    text = "Агафья Иванова не умерла в 1861 году. Умер Ивановъ в 1871 году."

    def predict(chunk, _):
        name = candidate(chunk, "Агафья Иванова")
        return {
            "entities": {"person": [name]},
            "relation_extraction": {
                "death_date": [
                    {"head": name, "tail": candidate(chunk, "1861")},
                    {"head": candidate(chunk, "Ивановъ"), "tail": candidate(chunk, "1871")},
                ]
            },
        }

    assert GLiNERExtractor(model=Boundary(predict)).extract(request(text)).facts == []


def test_legacy_result_serializes_without_experimental_evidence():
    result = BaselineExtractor().extract(request("Иван Иванович Иванов."))
    assert "evidence" not in result.model_dump()
    assert ExtractionResult.model_validate_json(result.model_dump_json()) == result


def test_overlapping_chunks_preserve_repeated_mentions_and_remove_duplicates():
    name = "Иванъ Сидоровъ"
    text = f"{'а ' * 48}{name} {'я ' * 45}{name} {'б ' * 30}"
    calls = []

    def predict(chunk, _):
        calls.append(chunk)
        return {"entities": {"person": [candidate(chunk, name)] if name in chunk else []}}

    settings = GLiNERSettings(chunk_chars=128, overlap_chars=40)
    result = GLiNERExtractor(settings, model=Boundary(predict)).extract(request(text))
    assert sum(name in chunk for chunk in calls) > 2
    assert all(len(chunk) <= 128 for chunk in calls)
    assert [span.start for span in result.spans] == [m.start() for m in re.finditer(name, text)]
    spans = list(windows("а" * 480, 128, 40))
    assert "".join(chunk for _, chunk in spans) == "а" * 480


@pytest.mark.parametrize("fallback", [True, False])
def test_cuda_failure_fallback_restarts_request(fallback):
    text = "Алексей Никитинъ " + "а " * 150

    class FailingBoundary:
        device = "cuda:0"
        fallback_reason = None

        def __init__(self):
            self.calls = []

        def predict(self, chunk, _):
            self.calls.append((self.device, chunk))
            if self.device == "cuda:0" and len(self.calls) == 2:
                raise RuntimeError("test CUDA OOM")
            if self.device == "cuda:0":
                return {"entities": {"person": [candidate(chunk, "Алексей Никитинъ")]}}
            return {}

        def can_retry_on_cpu(self, exc):
            return self.device == "cuda:0" and "OOM" in str(exc)

        def to_cpu(self, reason):
            self.device = "cpu"
            self.fallback_reason = reason

    model = FailingBoundary()
    settings = GLiNERSettings(
        chunk_chars=128, overlap_chars=40, device="cuda", cpu_fallback=fallback
    )
    extractor = GLiNERExtractor(settings, model=model)
    if not fallback:
        with pytest.raises(RuntimeError, match="test CUDA OOM"):
            extractor.extract(request(text))
        return
    result = extractor.extract(request(text))
    assert model.calls[2] == ("cpu", model.calls[0][1])
    assert result.mentions == []
    assert any("CPU fallback" in limitation for limitation in result.limitations)


def test_legacy_provider_requires_explicit_selection(monkeypatch):
    monkeypatch.delenv("ISTOKI_NLP_PROVIDER", raising=False)
    with pytest.raises(ValueError, match="ISTOKI_NLP_PROVIDER"):
        create_extractor()
    monkeypatch.setattr("genealogy_extraction.persons.person_extractor", lambda: "natasha")
    assert create_extractor("natasha") == "natasha"
    monkeypatch.setenv("ISTOKI_NLP_PROVIDER", "gliner25")
    monkeypatch.setenv("ISTOKI_GLINER_DEVICE", "cuda:1")
    monkeypatch.setattr("genealogy_extraction.gliner25.GLiNERExtractor", lambda settings: settings)
    assert create_extractor().device == "cuda:1"
    with pytest.raises(ValueError, match="ISTOKI_NLP_PROVIDER"):
        create_extractor("other")


def test_cuda_preflight_checks_pascal_compatible_kernels():
    torch = SimpleNamespace(
        cuda=SimpleNamespace(
            is_available=lambda: True,
            device_count=lambda: 1,
            get_device_capability=lambda _: (6, 1),
            get_arch_list=lambda: ["sm_60", "sm_75"],
        ),
        ones=MagicMock(),
        float32="float32",
    )
    assert cuda_device(torch, "auto") == "cuda:0"
    torch.ones.assert_called_once_with((16, 16), device="cuda:0", dtype="float32")
    torch.cuda.get_arch_list = lambda: ["sm_75"]
    with pytest.raises(RuntimeError, match="do not cover"):
        cuda_device(torch, "cuda:0")
    with pytest.raises(RuntimeError, match="CUDA is unavailable"):
        cuda_device(torch, "cuda:1")


def test_missing_predictions_are_misses_in_reviewed_kozlovka_cases():
    gold = Path(__file__).parents[1] / "experiment" / "kozlovka-gold.json"
    cases = list(load_cases(gold))
    assert len(cases) == 9
    model = GLiNERExtractor(model=Boundary(lambda *_: {}))
    quality = evaluate([model.extract(req) for req, _, _ in cases], cases)
    assert quality["per_type"]["mention"]["fn"] == 22
    assert quality["per_type"]["spouse"]["fn"] == 1
    assert quality["per_type"]["marriage_date"]["fn"] == 2
    assert quality["per_type"]["source:archive_reference"]["fn"] == 1
    assert quality["micro"]["recall"] == 0
    assert quality["micro"]["precision"] is None


def test_kozlovka_spouse_pair_is_counted_once_in_either_direction():
    gold = Path(__file__).parents[1] / "experiment" / "kozlovka-gold.json"
    req, _, expected = next(case for case in load_cases(gold) if case[0].page_id == "spouse-147")

    def predict(chunk, _):
        left = candidate(chunk, "Сергея Васильева")
        right = candidate(chunk, "Агафья Иванова")
        return {
            "entities": {"person": [left, right]},
            "relation_extraction": {
                "spouse": [{"head": left, "tail": right}, {"head": right, "tail": left}]
            },
        }

    result = GLiNERExtractor(model=Boundary(predict)).extract(req)
    quality = evaluate([result], [(req, {"mention", "spouse"}, expected)])
    assert quality["per_type"]["spouse"]["tp"] == 1
    assert quality["per_type"]["spouse"]["fp"] == 0
    assert quality["micro"]["f1"] == 1.0
