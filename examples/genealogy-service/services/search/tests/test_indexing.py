import pytest
from genealogy_search.indexing import CHUNK_SIZE, chunks, mention_rows, normalize_index_text


def test_chunk_coverage_original_offsets_and_normalization():
    value = ("Въ селѣ. Іоаннъ. " * 4000) + "Конец"
    result = list(chunks(value))
    assert len(result) > 1 and result[0].start == 0 and result[-1].finish == len(value)
    assert all(c.text == value[c.start : c.finish] and len(c.text) <= CHUNK_SIZE for c in result)
    assert all(a.finish >= b.start for a, b in zip(result, result[1:], strict=False))
    assert normalize_index_text("Въ селѣ Іоаннъ") == "в селе иоанн"
    assert list(chunks("")) == []


def test_size_bound_is_explicit_not_truncation():
    with pytest.raises(ValueError):
        list(chunks("x" * 2_000_001))


def test_mentions_without_parts_do_not_invent_name_components():
    rows = mention_rows(
        [
            {
                "id": "m",
                "name": {"value": "Петровъ Иванъ", "original": "Петровъ Иванъ"},
                "original_text": "Петровъ Иванъ",
            }
        ],
        [],
    )
    assert rows[0]["normalized_name"] == "петров иван"
    assert rows[0]["surname"] is None and rows[0]["given_name"] is None
    with pytest.raises(ValueError):
        mention_rows([], [{"id": "f", "subject_id": "missing"}])
