"""Fixed proposed relationship, not a genealogy algorithm."""

from copy import deepcopy


def suggest(mention, fixture):
    result = deepcopy(fixture)
    result["depends_on_ids"] = [mention["id"]]
    return result
