"""Invented observations, fixed positive responses, exact source spans."""

import pytest
from genealogy_extraction.semantic import rebuild
from genealogy_extraction.semantic_resume import ContinueSemantic
from test_semantic import completion, sample
from test_semantic_coverage import published
from test_semantic_resume import Memory
from test_semantic_scheduler import config, runtime
from test_semantic_v42 import packet

A = "Дмитрий Федорович Лаптев"
B = "Наталья Ильинична Селезнева"
BIRTH = f"{A} родился 11 марта 1879 года в Твери"
DEATH = f"{A} умер 4 апреля 1942 года в Казани"


def execute(tmp_path, text, version, *, forged=False):
    tmp_path.mkdir(parents=True, exist_ok=True)
    cfg = config(tmp_path / "ledger", 1)
    ledger = Memory(cfg)
    calls = []

    def answer(_, body):
        data = packet(body)
        calls.append(data)
        reply = dict(confirmed=list(data["candidates"]))
        if "additional_facts" in body["response_format"]["schema"]["properties"]:
            reply["additional_facts"] = []
            if forged:
                # The transport deliberately supplies incorrect local evidence.
                # All proposals still pass the original source scope checks.
                for ref, (name, _, _) in data["persons"].items():
                    if name == A and "не родился" in text:
                        reply["additional_facts"].append(
                            dict(k="birth_date", a=ref, b=None, v="1879-03-11", q=text)
                        )
                    if name == B:
                        reply["additional_facts"].append(
                            dict(k="birth_place", a=ref, b=None, v="Казани", q=text)
                        )
        return completion(reply)

    def process():
        worker = runtime(cfg, answer, review=10, tokenize=lambda _: 120)
        worker.client.settings = worker.client.settings.model_copy(
            update={"semantic_version": version}
        )
        worker.semantic_store = ledger
        return worker.extract(sample(text))

    for _ in range(10):
        try:
            result = process()
            break
        except ContinueSemantic:
            pass
    else:
        pytest.fail("No completion")
    before = len(calls)
    assert process().facts == result.facts
    assert len(calls) == before
    for fact in result.facts:
        span = next(s for s in result.spans if s.entity_id == fact.id)
        assert fact.source_refs[0].quote == text[span.start : span.end]
    assert set(rebuild(result.request, [r.semantic_window for r in result.reviews])[1]) == {
        f.id for f in result.facts
    }
    return result, calls


@pytest.mark.parametrize(
    "prefix,tail,expected",
    [
        (
            BIRTH,
            ", но не работал на фабрике.",
            {("birth_date", "1879-03-11"), ("birth_place", "Тверь")},
        ),
        (
            DEATH,
            ", но не служил в армии.",
            {("death_date", "1942-04-04"), ("death_place", "Казань")},
        ),
        (
            BIRTH,
            "; но он не участвовал в экспедиции.",
            {("birth_date", "1879-03-11"), ("birth_place", "Тверь")},
        ),
        (
            BIRTH,
            ", а на фабрике не работал.",
            {("birth_date", "1879-03-11"), ("birth_place", "Тверь")},
        ),
        (
            BIRTH,
            f", а {B} не обучалась в гимназии.",
            {("birth_date", "1879-03-11"), ("birth_place", "Тверь")},
        ),
        (
            f"{A} 11 марта 1879 года родился в Твери",
            ", но не работал на фабрике.",
            {("birth_date", "1879-03-11"), ("birth_place", "Тверь")},
        ),
    ],
)
def test_precisely_separated_unrelated_negation_keeps_positive_event(
    tmp_path, prefix, tail, expected
):
    baseline, _ = execute(tmp_path / "baseline", prefix + tail, "4.2")
    assert not baseline.facts
    result, calls = execute(tmp_path / "candidate", prefix + tail, "4.3")
    assert set(published(result)) == expected
    assert len(calls) <= 2
    for fact in result.facts:
        assert fact.source_refs[0].quote == prefix
        assert fact.source_refs[0].quote.startswith(A)


@pytest.mark.parametrize(
    "text",
    [
        f"{A} не родился 11 марта 1879 года в Твери, но не работал на фабрике.",
        f"{A} родился не 11 марта 1879 года в Твери, но не работал на фабрике.",
        f"{A} 11 марта 1879 года в Твери не родился, но не работал на фабрике.",
        f"{A} умер не 4 апреля 1942 года, но не служил в армии.",
        f"{BIRTH}, но не в Твери, а в Москве.",
        f"{BIRTH}, но не работал, потому что умер в детстве.",
        f"{BIRTH}, но не работал, и место рождения указано неверно.",
        f"{BIRTH}, но не работал в городе, где родился.",
        f"{A} и {B} родились 11 марта 1879 года, но не работали на фабрике.",
        f"{A} возможно родился 11 марта 1879 года в Твери, но не работал на фабрике.",
        f"{A} родился ли 11 марта 1879 года в Твери, но не работал на фабрике?",
        f"{BIRTH}, а {B} не родилась 11 марта 1879 года в Твери.",
    ],
)
def test_ambiguous_or_actual_life_event_denial_is_not_repaired(tmp_path, text):
    baseline, _ = execute(tmp_path / "baseline", text, "4.2")
    result, _ = execute(tmp_path / "candidate", text, "4.3")
    assert set(published(result)) == set(published(baseline))
    assert not result.facts


def test_separated_positive_controls_and_chronology(tmp_path):
    text = BIRTH + ". Он не работал на фабрике."
    for version in ("4.2", "4.3"):
        result, calls = execute(tmp_path / version, text, version)
        assert set(published(result)) == {("birth_date", "1879-03-11"), ("birth_place", "Тверь")}
        assert len(calls) <= 2


@pytest.mark.parametrize(
    "tail",
    [
        ". Сведения о его рождении ошибочны.",
        ". Дата рождения не подтверждена.",
        ". Он не родился 11 марта 1879 года.",
    ],
)
def test_unbound_explicit_life_denial_elsewhere_keeps_scope_closed(tmp_path, tail):
    text = BIRTH + ", но не работал на фабрике" + tail
    result, _ = execute(tmp_path, text, "4.3")
    assert not result.facts


def test_adversarial_discovery_cannot_attach_tail_location_to_another_person(tmp_path):
    text = BIRTH + f", а {B} не обучалась в Казани."
    result, _ = execute(tmp_path, text, "4.3", forged=True)
    assert set(published(result)) == {("birth_date", "1879-03-11"), ("birth_place", "Тверь")}
    assert all(f.source_refs[0].quote == BIRTH for f in result.facts)


def test_adversarial_discovery_cannot_publish_denied_event(tmp_path):
    text = f"{A} не родился 11 марта 1879 года в Твери, но не работал на фабрике."
    result, _ = execute(tmp_path, text, "4.3", forged=True)
    assert not result.facts
