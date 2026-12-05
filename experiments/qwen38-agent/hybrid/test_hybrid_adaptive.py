"""Offline tests for adaptive extraction mode selection."""

import unittest
from unittest.mock import Mock

from genealogy_extraction.core import ExtractionRequest
from genealogy_extraction.qwen import QwenSettings

from hybrid_adaptive import AdaptiveHybridExtractor


def make_request(long=False, document_type="newspaper"):

    paragraphs = [
        "В районе начались полевые работы.",
        "Рабочие обсудили новый план.",
        "Сельские школы получили книги.",
        "В деревне открылась библиотека.",
        "На собрании обсуждались итоги.",
        "Работы продолжились утром.",
        "Предприятие выполнило план.",
        "Газета сообщила о результатах.",
    ]

    return ExtractionRequest(
        document_id="adaptive-document",
        page_id="adaptive-page",
        source_id="adaptive-source",
        input_version_id="adaptive-version",
        document_type=document_type,
        page_number=1,
        text=(chr(10) * 2).join(
            paragraphs * (5 if long else 1)
        ),
        fragments=[],
    )


class AdaptiveTests(unittest.TestCase):

    def setUp(self):
        self.client = Mock(
            settings=QwenSettings(
                context_tokens=4096,
                max_tokens=2048,
            )
        )

        self.extractor = AdaptiveHybridExtractor(
            self.client
        )

    def tearDown(self):
        self.client.complete.assert_not_called()

    def check_mode(self, request, expected):

        self.extractor._prepare_batches(request)

        self.assertEqual(
            self.extractor.selected_mode,
            expected,
        )

        self.assertEqual(
            bool(self.extractor._batch_plan),
            expected == "hybrid-v3",
        )

    def test_short_document(self):
        self.check_mode(
            make_request(),
            "hybrid-v2",
        )

    def test_long_document(self):
        self.check_mode(
            make_request(long=True),
            "hybrid-v3",
        )

    def test_metric_book(self):
        self.check_mode(
            make_request(
                long=True,
                document_type="metric_book",
            ),
            "original",
        )

    def test_revision_list(self):
        self.check_mode(
            make_request(
                long=True,
                document_type="revision_list",
            ),
            "original",
        )

    def test_observer_disables_batching(self):
        self.extractor.observe = Mock()

        self.check_mode(
            make_request(long=True),
            "hybrid-v2",
        )

    def test_configurable_threshold(self):
        self.extractor.min_batch_chars = 100000

        self.check_mode(
            make_request(long=True),
            "hybrid-v2",
        )

    def test_insufficient_eligible_units(self):
        self.extractor.min_batch_units = 10000

        self.check_mode(
            make_request(long=True),
            "hybrid-v2",
        )

    def test_state_reset_between_documents(self):
        self.check_mode(
            make_request(long=True),
            "hybrid-v3",
        )

        self.check_mode(
            make_request(),
            "hybrid-v2",
        )

        self.assertFalse(
            self.extractor._batch_ready
        )

        self.assertEqual(
            self.extractor.batch_stats["planned_batches"],
            0,
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
