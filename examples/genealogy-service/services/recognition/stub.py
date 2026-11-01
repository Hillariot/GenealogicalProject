"""Fixed fixture, not OCR or extraction."""

from copy import deepcopy


def recognize(document, fixture):
    result = deepcopy(fixture)
    result["original_text"] = document["original_text"]
    result["source_refs"][0]["document_id"] = document["id"]
    return result
