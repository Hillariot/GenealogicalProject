"""Offline regression tests for the hybrid extractor."""

import unittest
from types import SimpleNamespace

from genealogy_extraction.hybrid.hybrid_extractor import HybridQwenExtractor
from genealogy_extraction.hybrid.hybrid_reviewer import merge_mentions
from genealogy_extraction.qwen_extraction import (
    Projection,
    QwenExtractor,
)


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

        secondary.mentions["a"] = candidate("a", "Гуськова", 0, 8)

        self.assertEqual(merge_mentions(primary, secondary), 1)
        self.assertIn("a", primary.mentions)

    def test_duplicate(self):
        primary = Projection()
        primary.mentions["a"] = candidate("a", "Иванов", 0, 6)

        secondary = Projection()
        secondary.mentions.update(primary.mentions)

        self.assertEqual(merge_mentions(primary, secondary), 0)
        self.assertEqual(len(primary.mentions), 1)

    def test_conflicting_names(self):
        primary = Projection()
        primary.mentions["a"] = candidate("a", "Райзо Романов", 0, 13)

        secondary = Projection()
        secondary.mentions["b"] = candidate("b", "Романов", 6, 13)

        self.assertEqual(merge_mentions(primary, secondary), 0)
        self.assertIn("a", primary.mentions)
        self.assertNotIn("b", primary.mentions)
        self.assertTrue(primary.issues)

    def test_suspicious_candidate(self):
        primary = Projection()
        secondary = Projection()

        secondary.mentions["a"] = candidate("a", "Районо Петров", 0, 13)

        self.assertEqual(merge_mentions(primary, secondary), 0)
        self.assertTrue(primary.issues)

    def test_existing_facts_preserved(self):
        primary = Projection()
        primary.facts["existing"] = object()

        before = primary.facts.copy()

        secondary = Projection()
        secondary.mentions["a"] = candidate("a", "Иванов", 0, 6)

        merge_mentions(primary, secondary)

        self.assertEqual(primary.facts, before)

    def test_repeated_name_different_positions(self):
        primary = Projection()
        secondary = Projection()

        primary.mentions["a"] = candidate("a", "Иванов", 0, 6)
        secondary.mentions["b"] = candidate("b", "Иванов", 20, 26)

        self.assertEqual(merge_mentions(primary, secondary), 1)
        self.assertEqual(len(primary.mentions), 2)


class IntegrationTests(unittest.TestCase):
    def test_standard_and_hybrid_use_one_source_grounded_review(self):
        from test_qwen import client, prompts, source

        text = "Иван Петрович Сидоров родился 1860 года"
        for kind in (QwenExtractor, HybridQwenExtractor):

            def reply(body):
                reviewing = "Дополнительная независимая проверка" in body["messages"][0]["content"]
                return {
                    "mentions": [
                        {
                            "id": "m",
                            "name": "Иван Петрович Сидоров",
                            "quote": "Иван Петрович Сидоров",
                        }
                    ]
                    if reviewing
                    else [],
                    "facts": [],
                }

            runtime, calls = client(reply, retries=0)
            result = kind(runtime).extract(source(text))
            self.assertEqual(len(prompts(calls)), 2)
            self.assertEqual(len(result.mentions), 1)
            self.assertEqual(result.diagnostics.review_calls, 1)
            self.assertEqual(result.reviews[0].status, "completed")

    def test_hard_budget_is_shared_across_calls(self):
        from genealogy_extraction.review_runtime import ReviewBudget
        from test_qwen import client, prompts, source

        runtime, calls = client({"mentions": [], "facts": []}, retries=0)
        budget = ReviewBudget(1)
        extractor = HybridQwenExtractor(runtime)
        extractor.review_budget = budget
        for page in (1, 2):
            extractor.extract(source("Иван Петрович Сидоров родился 1860 года", page=page))
        self.assertEqual(budget.used, 1)
        self.assertEqual(len(prompts(calls)), 3)

    def test_review_failure_keeps_primary_source(self):
        import httpx
        from test_qwen import client, source

        def reply(body):
            if "Дополнительная независимая проверка" in body["messages"][0]["content"]:
                return httpx.Response(503)
            return {
                "mentions": [
                    {"id": "m", "name": "Иван Петрович Сидоров", "quote": "Иван Петрович Сидоров"}
                ],
                "facts": [],
            }

        runtime, _ = client(reply, retries=0)
        result = HybridQwenExtractor(runtime).extract(
            source("Иван Петрович Сидоров родился 1860 года")
        )
        self.assertEqual(len(result.mentions), 1)
        self.assertEqual(result.reviews[0].status, "unavailable")

    def test_zero_supplementary_budget_has_no_second_pass(self):
        from test_qwen import client, prompts, source

        runtime, calls = client({"mentions": [], "facts": []}, retries=0)
        result = HybridQwenExtractor(runtime, max_reviews=0).extract(
            source("Иван Петрович Сидоров родился 1860 года")
        )
        self.assertEqual(len(prompts(calls)), 1)
        self.assertEqual(result.reviews[0].termination_reason, "disabled")
