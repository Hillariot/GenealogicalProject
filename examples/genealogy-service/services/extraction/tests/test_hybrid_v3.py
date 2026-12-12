"""Offline batch integration tests."""

import unittest
from unittest.mock import Mock, patch

from genealogy_extraction.core import ExtractionRequest
from genealogy_extraction.hybrid.hybrid_extractor import HybridQwenExtractor
from genealogy_extraction.hybrid.hybrid_v3 import HybridV3Extractor
from genealogy_extraction.qwen import (
    QwenContextExceeded,
    QwenSettings,
)
from genealogy_extraction.qwen_extraction import Projection


class BatchIntegrationTests(unittest.TestCase):
    def setUp(self):

        self.request = ExtractionRequest(
            document_id="synthetic-batch-document",
            page_id="synthetic-batch-page",
            source_id="synthetic-batch-source",
            input_version_id="synthetic-batch-version",
            document_type="newspaper",
            page_number=1,
            text=(chr(10) * 2).join(
                [
                    "В районе начались полевые работы.",
                    "Рабочие обсудили новый план.",
                    "Сельские школы получили книги.",
                    "В деревне открылась библиотека.",
                    "На собрании обсуждались итоги.",
                    "Работы продолжились утром.",
                    "Предприятие выполнило план.",
                    "Газета сообщила о результатах.",
                ]
            ),
            fragments=[],
        )

        self.extractor = HybridV3Extractor(
            Mock(
                settings=QwenSettings(
                    context_tokens=4096,
                    max_tokens=2048,
                )
            )
        )

        self.extractor._prepare_batches(self.request)

        self.assertTrue(
            self.extractor._batch_plan,
            "Synthetic fixture produced no eligible batches",
        )

        self.batch = next(iter(self.extractor._batch_plan.values()))

        self.responses = {f"r{index}": Projection() for index, _ in self.batch}

    def attempt(self, unit):

        return self.extractor._attempt(
            self.request,
            unit,
            "test instruction",
            {"segments": []},
        )

    def test_batch_called_once(self):

        with (
            patch(
                "genealogy_extraction.hybrid.hybrid_v3.extract_batch",
                return_value=self.responses,
            ) as batch_call,
            patch.object(
                HybridQwenExtractor,
                "_attempt",
            ) as single,
        ):
            for index, unit in self.batch:
                self.assertIs(
                    self.attempt(unit),
                    self.responses[f"r{index}"],
                )

            batch_call.assert_called_once()
            single.assert_not_called()

    def test_invalid_record_fallback(self):

        index, failed_unit = self.batch[0]

        self.responses[f"r{index}"].issues.append("test validation error")

        fallback = Projection()

        with (
            patch(
                "genealogy_extraction.hybrid.hybrid_v3.extract_batch",
                return_value=self.responses,
            ),
            patch.object(
                HybridQwenExtractor,
                "_attempt",
                return_value=fallback,
            ) as single,
        ):
            self.assertIs(
                self.attempt(failed_unit),
                fallback,
            )

            for index, unit in self.batch[1:]:
                self.assertIs(
                    self.attempt(unit),
                    self.responses[f"r{index}"],
                )

            single.assert_called_once()

            self.assertEqual(
                self.extractor.batch_stats["batch_rejected_units"],
                1,
            )

    def test_context_limit_fallback(self):

        with (
            patch(
                "genealogy_extraction.hybrid.hybrid_v3.extract_batch",
                side_effect=QwenContextExceeded("Test context limit"),
            ) as batch_call,
            patch.object(
                HybridQwenExtractor,
                "_attempt",
                return_value=Projection(),
            ) as single,
        ):
            for _, unit in self.batch:
                self.attempt(unit)

            batch_call.assert_called_once()

            self.assertEqual(
                single.call_count,
                len(self.batch),
            )

    def test_invalid_batch_fallback(self):

        with (
            patch(
                "genealogy_extraction.hybrid.hybrid_v3.extract_batch",
                side_effect=ValueError("Invalid record IDs"),
            ) as batch_call,
            patch.object(
                HybridQwenExtractor,
                "_attempt",
                return_value=Projection(),
            ) as single,
        ):
            for _, unit in self.batch:
                self.attempt(unit)

            batch_call.assert_called_once()

            self.assertEqual(
                single.call_count,
                len(self.batch),
            )

    def test_no_batching_for_metric_books(self):

        request = self.request.model_copy(update={"document_type": "metric_book"})

        self.extractor._prepare_batches(request)

        self.assertFalse(self.extractor._batch_plan)

    def test_no_batching_with_observer(self):

        self.extractor.observe = Mock()

        self.extractor._prepare_batches(self.request)

        self.assertFalse(self.extractor._batch_plan)


if __name__ == "__main__":
    unittest.main(verbosity=2)
