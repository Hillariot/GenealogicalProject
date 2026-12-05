import json
import re

STOPWORDS = {
    "который", "которые", "этого", "своей",
    "свою", "также", "должны", "данный",
    "было", "будет", "работы", "работа"
}


def words(text):
    return {
        word for word in re.findall(
            r"[а-яёa-z0-9]+", text.casefold()
        )
        if len(word) >= 4 and word not in STOPWORDS
    }


def select_context(cache, index, fragment):
    current = words(fragment)
    candidates = {}

    for path in sorted(cache.glob("chunk_*.json")):
        report = json.loads(
            path.read_text(encoding="utf-8")
        )

        if report["chunk"] >= index:
            continue

        for fact in report.get("verified", []):
            value = fact["value"]
            category = fact["category"]

            if not value or len(value) > 160:
                continue

            shared = words(value) & current

            if not shared:
                continue

            score = len(shared) * 3

            if category == "people":
                score += 2

            if value.casefold() in fragment.casefold():
                score += 5

            key = (category, value.casefold())

            candidate = {
                "category": category,
                "value": value,
                "score": score
            }

            if (
                key not in candidates
                or score > candidates[key]["score"]
            ):
                candidates[key] = candidate

    ordered = sorted(
        candidates.values(),
        key=lambda item: (
            -item["score"],
            item["category"],
            item["value"]
        )
    )

    return [
        {
            "category": item["category"],
            "value": item["value"]
        }
        for item in ordered[:5]
    ]


def render_context(fragment, context):
    if not context:
        return fragment

    compact = json.dumps(
        context,
        ensure_ascii=False,
        separators=(",", ":")
    )

    return (
        "Справка из предыдущих фрагментов "
        "(не источник новых фактов и цитат):\n"
        + compact
        + "\nТекущий фрагмент. "
        "Извлекай факты и цитаты только из него:\n"
        + fragment
    )
