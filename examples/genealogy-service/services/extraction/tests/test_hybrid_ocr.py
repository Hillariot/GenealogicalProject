"""Offline regression tests for native OCR batching."""

import unittest
from unittest.mock import Mock

from genealogy_extraction.core import (
    ExtractionRequest,
    ExtractionResult,
)
from genealogy_extraction.hybrid.hybrid_adaptive import AdaptiveHybridExtractor
from genealogy_extraction.hybrid.hybrid_batch import (
    BatchResult,
    eligible,
    extract_batch,
    plan_batches,
)
from genealogy_extraction.hybrid.hybrid_extractor import HybridQwenExtractor
from genealogy_extraction.qwen import QwenSettings
from genealogy_extraction.segmentation import record_units
from genealogy_ocr.result import OCRFragment

NAMES = [
    "Иванов",
    "Петров",
    "Сидоров",
    "Кузнецов",
    "Васильев",
    "Смирнов",
    "Гуськова",
    "Лысенков",
]

PARAGRAPHS = [
    "Председатель Иванов сообщил об итогах работ.",
    "Секретарь Петров выступил на собрании.",
    "Корреспондент Сидоров посетил предприятие.",
    "Редактор Кузнецов подготовил публикацию.",
    "Агроном Васильев рассказал о посевной.",
    "Инженер Смирнов представил новый план.",
    "Гуськова.",
    "А. Лысенков.",
]


def make_request():
    fragments = []

    for column in range(2):
        x = 20 + column * 500
        block_id = f"synthetic-block-{column}"

        fragments.append(
            OCRFragment(
                kind="block",
                fragment_id=block_id,
                order=column,
                text="\n\n".join(PARAGRAPHS[column * 4 : column * 4 + 4]),
                bbox=(x, 20, x + 450, 450),
            )
        )

        for row in range(4):
            index = column * 4 + row
            y = 30 + row * 100

            fragments.append(
                OCRFragment(
                    kind="line",
                    fragment_id=f"synthetic-line-{index}",
                    parent_id=block_id,
                    order=index,
                    text=PARAGRAPHS[index],
                    bbox=(x + 10, y, x + 440, y + 30),
                    review_status=("review_required" if index == 6 else None),
                )
            )

    return ExtractionRequest(
        document_id="synthetic-ocr-document",
        page_id="synthetic-ocr-page",
        source_id="synthetic-ocr-source",
        input_version_id="synthetic-ocr-version",
        document_type="newspaper",
        page_number=1,
        text="\n\n".join(PARAGRAPHS),
        fragments=fragments,
    )


def fake_complete(instruction, source, response_type):
    def record(payload):
        mentions = []

        for segment in payload["segments"]:
            assert "Гуськова" not in segment

            for name in NAMES:
                if name in segment:
                    mentions.append(
                        {
                            "id": f"m{len(mentions) + 1}",
                            "name": name,
                            "quote": segment,
                        }
                    )

        return {"mentions": mentions, "facts": []}

    if response_type is BatchResult:
        return response_type.model_validate(
            {
                "records": [
                    {
                        "record_id": item["record_id"],
                        **record(item),
                    }
                    for item in source["records"]
                ]
            }
        )

    return response_type.model_validate(record(source))


class OCRBatchTests(unittest.TestCase):
    def setUp(self):
        self.request = make_request()

        self.units = record_units(
            self.request,
            newspaper_chars=650,
            newspaper_people=5,
        )

        self.client = Mock(
            settings=QwenSettings(
                context_tokens=4096,
                max_tokens=2048,
            )
        )

        self.client.complete.side_effect = fake_complete

    def test_native_ocr_batch_plan(self):
        batches = plan_batches(self.request, self.units)

        self.assertEqual(
            [[i for i, _ in batch] for batch in batches],
            [[1, 2, 3, 4], [5, 6], [7], [8]],
        )

        self.assertEqual(
            sum(eligible(self.request, unit) for unit in self.units),
            7,
        )

        self.assertTrue(self.units[6].review_only)

    def test_cross_column_batch_rejected(self):
        with self.assertRaises(ValueError):
            extract_batch(
                self.client,
                self.request,
                [(1, self.units[0]), (5, self.units[4])],
            )

        self.client.complete.assert_not_called()

    def test_review_only_batch_rejected(self):
        with self.assertRaises(ValueError):
            extract_batch(
                self.client,
                self.request,
                [(7, self.units[6])],
            )

        self.client.complete.assert_not_called()

    def test_missing_native_geometry_rejected(self):
        unit = self.units[0]

        unit.part.lines[0].fragment.bbox = None

        self.assertFalse(eligible(self.request, unit))

    def test_full_extraction_preserves_evidence(self):
        original = HybridQwenExtractor(
            self.client,
            max_reviews=0,
        ).extract(self.request)

        self.assertEqual(self.client.complete.call_count, 7)

        self.client.complete.reset_mock()

        extractor = AdaptiveHybridExtractor(
            self.client,
            max_reviews=0,
            min_batch_chars=1,
            min_batch_units=2,
        )

        result = extractor.extract(self.request)

        self.assertEqual(extractor.selected_mode, "hybrid-v3")

        self.assertEqual(self.client.complete.call_count, 3)

        result = ExtractionResult.model_validate_json(result.model_dump_json())

        self.assertEqual(len(result.mentions), 7)

        self.assertEqual(len(result.records), 8)
        self.assertTrue(result.locations)

        self.assertEqual(
            original.model_dump(exclude={"limitations"}),
            result.model_dump(exclude={"limitations"}),
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
