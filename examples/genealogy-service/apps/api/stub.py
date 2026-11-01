"""Data assembly stub, no HTTP server."""

from copy import deepcopy


def assemble(document, mention, relationship, fixture):
    result = deepcopy(fixture)
    result["input_ids"] = [document["id"]]
    result["result_ids"] = [mention["id"], relationship["id"]]
    return result
