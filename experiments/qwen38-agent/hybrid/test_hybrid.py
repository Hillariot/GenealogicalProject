"""Offline regression tests for the hybrid extractor."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from genealogy_extraction.qwen import QwenUnavailable
from genealogy_extraction.qwen_extraction import (
    QwenExtractor,
    Projection,
)

from hybrid_extractor import HybridQwenExtractor
from hybrid_reviewer import merge_mentions


def candidate(key, name, start, end):
    return (
        SimpleNamespace(
            id=key,
            original_text=name,
        ),
        SimpleNamespace(
            start=start,
            end=end,
        ),
    )


class MergeTests(unittest.TestCase):

    def test_add_new_mention(self):
        primary = Projection()
        secondary = Projection()

        secondary.mentions["a"] = candidate(
            "a", "Гуськова", 0, 8
        )

        self.assertEqual(
            merge_mentions(primary, secondary), 1
        )
        self.assertIn("a", primary.mentions)

    def test_duplicate(self):
        primary = Projection()
        primary.mentions["a"] = candidate(
            "a", "Иванов", 0, 6
        )

        secondary = Projection()
        secondary.mentions.update(primary.mentions)

        self.assertEqual(
            merge_mentions(primary, secondary), 0
        )
        self.assertEqual(len(primary.mentions), 1)

    def test_conflicting_names(self):
        primary = Projection()
        primary.mentions["a"] = candidate(
            "a", "Райзо Романов", 0, 13
        )

        secondary = Projection()
        secondary.mentions["b"] = candidate(
            "b", "Романов", 6, 13
        )

        self.assertEqual(
            merge_mentions(primary, secondary), 0
        )
        self.assertIn("a", primary.mentions)
        self.assertNotIn("b", primary.mentions)
        self.assertTrue(primary.issues)

    def test_suspicious_candidate(self):
        primary = Projection()
        secondary = Projection()

        secondary.mentions["a"] = candidate(
            "a", "Районо Петров", 0, 13
        )

        self.assertEqual(
            merge_mentions(primary, secondary), 0
        )
        self.assertTrue(primary.issues)

    def test_existing_facts_preserved(self):
        primary = Projection()
        primary.facts["existing"] = object()

        before = primary.facts.copy()

        secondary = Projection()
        secondary.mentions["a"] = candidate(
            "a", "Иванов", 0, 6
        )

        merge_mentions(primary, secondary)

        self.assertEqual(primary.facts, before)

    def test_repeated_name_different_positions(self):
        primary = Projection()
        secondary = Projection()

        primary.mentions["a"] = candidate(
            "a", "Иванов", 0, 6
        )
        secondary.mentions["b"] = candidate(
            "b", "Иванов", 20, 26
        )

        self.assertEqual(
            merge_mentions(primary, secondary), 1
        )
        self.assertEqual(len(primary.mentions), 2)


class IntegrationTests(unittest.TestCase):

    def setUp(self):
        self.extractor = HybridQwenExtractor(
            Mock(), max_reviews=1
        )

        self.request = SimpleNamespace(
            document_type="newspaper",
            text="Гуськова.",
        )

        self.unit = SimpleNamespace(
            ranges=[(0, 9)]
        )

    def test_reviewer_connected(self):
        secondary = Projection()
        secondary.mentions["a"] = candidate(
            "a", "Гуськова", 0, 8
        )

        with patch.object(
            QwenExtractor,
            "_extract_unit",
            return_value=(Projection(), False, True),
        ), patch(
            "hybrid_reviewer.review_unit",
            return_value=secondary,
        ) as reviewer:

            result, _, _ = self.extractor._extract_unit(
                self.request, self.unit
            )

            reviewer.assert_called_once()

            self.assertIn("a", result.mentions)
            self.assertEqual(self.extractor.review_calls, 1)

    def test_review_budget(self):
        with patch.object(
            QwenExtractor,
            "_extract_unit",
            side_effect=lambda *a: (
                Projection(), False, True
            ),
        ), patch(
            "hybrid_reviewer.review_unit",
            return_value=Projection(),
        ) as reviewer:

            self.extractor._extract_unit(
                self.request, self.unit
            )

            self.extractor._extract_unit(
                self.request, self.unit
            )

            reviewer.assert_called_once()

            self.assertEqual(self.extractor.review_calls, 1)
            self.assertEqual(self.extractor.review_skipped, 1)

    def test_reviewer_failure_is_nonfatal(self):
        primary = Projection()

        with patch.object(
            QwenExtractor,
            "_extract_unit",
            return_value=(primary, False, True),
        ), patch(
            "hybrid_reviewer.review_unit",
            side_effect=QwenUnavailable("Test failure"),
        ):

            result, _, _ = self.extractor._extract_unit(
                self.request, self.unit
            )

            self.assertIs(result, primary)
            self.assertTrue(self.extractor.review_notes)

    def test_non_newspaper_unchanged(self):
        self.request.document_type = "metric_book"

        with patch.object(
            QwenExtractor,
            "_extract_unit",
            return_value=(Projection(), False, True),
        ), patch(
            "hybrid_reviewer.review_unit",
        ) as reviewer:

            self.extractor._extract_unit(
                self.request, self.unit
            )

            reviewer.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
