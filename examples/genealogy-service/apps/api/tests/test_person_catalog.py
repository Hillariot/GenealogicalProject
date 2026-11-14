"""Catalogue queries exercise the existing persisted matching projection, without new inference."""

import copy

from genealogy_api.models import MatchingMention, MatchingRecord, RelationProposal
from sqlalchemy import insert, select
from test_database import empty_store as empty_store
from test_database import store as store
from test_matches import matching as matching
from test_matches import seed_page
from test_uploads import api as api


def catalogue(m, **params):
    response = m.client.get("/api/v1/mentions", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def test_catalogue_filters_all_records_before_pagination(matching):
    m = matching
    a = seed_page(m, "Петров Иван Петрович родился 1860 года; место рождения: Тула")
    b = seed_page(m, "Сидоров Алексей Иванович родился 1880 года; место рождения: Самара")
    assert catalogue(m, q="петров иван")["items"][0]["mention_id"] == a["mention_id"]
    assert catalogue(m, q="тула")["total"] == 1
    assert catalogue(m, place="ТУЛА")["items"][0]["mention_id"] == a["mention_id"]
    assert (
        catalogue(m, period_from=1870, period_to=1900)["items"][0]["mention_id"] == b["mention_id"]
    )
    assert catalogue(m, place="Самара", period_to=1870)["total"] == 0
    assert catalogue(m, document_id=a["document_id"])["total"] == 1
    assert catalogue(m, q="%_")["total"] == 0  # Literal SQL wildcard characters.
    first = catalogue(m, limit=1, group_by="place")
    second = catalogue(m, limit=1, offset=1, group_by="place")
    assert first["total"] == second["total"] == 2
    assert first["items"][0]["mention_id"] != second["items"][0]["mention_id"]
    assert first["items"][0]["catalogue"]["group"] <= second["items"][0]["catalogue"]["group"]


def test_catalogue_explicit_surname_unknowns_and_period_groups(matching):
    m = matching

    a = seed_page(m, "Петров Иван Петрович родился 1860 года")
    # A synthetic extra occurrence with explicit components, appended without editing evidence.
    with m.engine.begin() as connection:
        row = dict(
            connection.execute(
                select(MatchingRecord.__table__).where(MatchingRecord.mention_id == a["mention_id"])
            )
            .mappings()
            .one()
        )
        prepared = copy.deepcopy(row["prepared"])
        prepared["record"]["mention"]["id"] = "catalogue-explicit-surname"
        prepared["record"]["mention"]["parts"]["surname"] = "Петров"
        connection.execute(
            insert(MatchingMention).values(id="catalogue-explicit-surname", page_id=row["page_id"])
        )
        connection.execute(
            insert(MatchingRecord).values(
                **{
                    **row,
                    "id": "catalogue-explicit-record",
                    "mention_id": "catalogue-explicit-surname",
                    "prepared": prepared,
                }
            )
        )
    assert catalogue(m, surname="ПЕТРОВ")["total"] == 1
    assert catalogue(m, group_by="surname")["items"][0]["catalogue"]["group"] == "петров"
    assert str(catalogue(m, group_by="period")["items"][0]["catalogue"]["group"]) == "1800"
    assert catalogue(m, place="неизвестно")["total"] == 0
    response = m.client.get("/api/v1/mentions", params={"period_from": 1900, "period_to": 1800})
    assert response.status_code == 422
    for params in ({"group_by": "bad"}, {"offset": -1}, {"period_from": 0}):
        assert m.client.get("/api/v1/mentions", params=params).status_code == 422


def test_catalogue_confirmed_relation_filter_is_not_identity_confirmation(matching):
    m = matching
    a = seed_page(m, "Петров Иван Петрович родился 1860 года")
    b = seed_page(m, "Сидоров Алексей Иванович родился 1880 года")
    with m.engine.begin() as connection:
        connection.execute(
            insert(RelationProposal).values(
                id="catalogue-relation",
                subject_id=a["mention_id"],
                object_id=b["mention_id"],
                kind="parent",
                event_key="catalogue",
                origin="automatic",
                status="confirmed",
            )
        )
    assert catalogue(m, confirmed=True)["total"] == 2
    assert catalogue(m, confirmed=False)["total"] == 0
    assert all(row["person_id"] is None for row in catalogue(m)["items"])
    assert all(row["catalogue"]["has_confirmed_relations"] for row in catalogue(m)["items"])


def test_catalogue_large_list_returns_bounded_page(matching):
    m = matching
    a = seed_page(m, "Петров Иван Петрович родился 1860 года")
    with m.engine.begin() as connection:
        row = dict(
            connection.execute(
                select(MatchingRecord.__table__).where(MatchingRecord.mention_id == a["mention_id"])
            )
            .mappings()
            .one()
        )
        mentions, records = [], []
        for i in range(1200):
            mid = f"catalogue-load-{i:05}"
            mentions.append({"id": mid, "page_id": row["page_id"]})
            prepared = copy.deepcopy(row["prepared"])
            prepared["record"]["mention"]["id"] = mid
            records.append({**row, "id": mid + "-record", "mention_id": mid, "prepared": prepared})
        connection.execute(insert(MatchingMention), mentions)
        connection.execute(insert(MatchingRecord), records)
    result = catalogue(m, q="Петров", limit=20, offset=1000, group_by="period")
    assert result["total"] == 1201 and len(result["items"]) == 20
    assert len({r["mention_id"] for r in result["items"]}) == 20
    assert result["items"][0]["current"]


def test_integrated_catalogue_cards_matching_and_relationship_decisions(matching):
    """A catalogue/card queries over B extraction and real persisted C decisions (synthetic text)."""
    from test_relationships import decide, detail, parent

    m = matching
    page, relationship_id, relationship = parent(m)
    response, _ = decide(m, relationship)
    assert response.status_code == 200, response.text
    rows = catalogue(m, document_id=page["document_id"], confirmed=True)["items"]
    assert len(rows) == 2
    for row in rows:
        assert row["person_id"] is None and row["current"]
        assert row["text_version_id"] == page["text_id"]
        assert row["extraction_version_id"] == page["extraction_id"]
        card = m.client.get("/api/v1/mentions/" + row["mention_id"])
        assert card.status_code == 200 and card.json()["record"] == row["record"]
        assert m.client.get(row["text_url"]).status_code == 200
        assert m.client.get(row["image_url"]).status_code == 200

    seed_page(m, "Петров Иван Петрович родился 1860 года")
    refreshed = m.client.post(
        f"/api/v1/mentions/{page['mention_id']}/matches", json={"min_score": 0}
    )
    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json()["match_ids"]
    saved = m.client.get(f"/api/v1/mentions/{page['mention_id']}/matches").json()
    match_id = saved["items"][0]["id"]
    comparison = m.client.get("/api/v1/matches/" + match_id).json()
    response = m.client.post(
        f"/api/v1/matches/{match_id}/decision",
        json={"action": "confirm", "revision_id": comparison["revision_id"]},
    )
    assert response.status_code == 200, response.text
    authoritative = m.client.get("/api/v1/matches/" + match_id).json()
    assert authoritative["status"] == "confirmed" and not authoritative["merge_performed"]
    assert detail(m, relationship_id)["status"] == "confirmed"
    assert catalogue(m, document_id=page["document_id"])["total"] == 2
    assert all(row["person_id"] is None for row in catalogue(m)["items"])
