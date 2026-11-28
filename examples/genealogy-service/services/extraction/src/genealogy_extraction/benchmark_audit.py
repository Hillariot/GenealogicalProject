"""Count actual llama.cpp requests and describe stage-wise evaluation failures."""

from collections import Counter
from statistics import median


def telemetry_summary(events):
    paths = Counter(event["path"] for event in events if "path" in event)
    summaries = {"http_requests": dict(paths)}
    for key in ("prompt_tokens", "completion_tokens", "preflight_tokens"):
        values = [event[key] for event in events if type(event.get(key)) is int]
        summaries[key] = {
            "samples": len(values),
            "total": sum(values) if values else None,
            "max": max(values, default=None),
        }
    generation = [event["generation_seconds"] for event in events if "generation_seconds" in event]
    summaries["median_completion_request_seconds"] = median(generation) if generation else None
    return summaries


def stage_errors(initial, first_verified, final, expected):
    """Separate raw mistakes, initial verification losses, and remaining losses."""
    return {
        "model_missing": sum(len(values - initial[key]) for key, values in expected.items()),
        "model_extra": sum(len(initial[key] - values) for key, values in expected.items()),
        "verifier_rejected_correct_initial": sum(
            len((values & initial[key]) - first_verified[key]) for key, values in expected.items()
        ),
        "verifier_missed_correct_initial": sum(
            len((values & initial[key]) - final[key]) for key, values in expected.items()
        ),
        "removed_incorrect_initial": sum(
            len((initial[key] - values) - final[key]) for key, values in expected.items()
        ),
        "correct_after_repair": sum(
            len((values & final[key]) - first_verified[key]) for key, values in expected.items()
        ),
    }
