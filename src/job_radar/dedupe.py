"""One opening, one record.

Companies often post one opening several times, once per city. Those copies have the same
company, text and title, apart from a city at the title's end, so they become one record that
lists every place.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Container, Mapping

from job_radar.places import place_in_title
from job_radar.state import Tracked


def merge_copies(
    jobs: Mapping[str, Tracked], tracked: Container[str]
) -> tuple[dict[str, Tracked], set[str]]:
    """The merged jobs, and the keys that now live inside another record.

    The copy that was already tracked keeps its key, so that merging never looks like one job
    closing and another opening.
    """
    groups: dict[tuple[str, ...], list[str]] = defaultdict(list)
    for key, job in jobs.items():
        record = job.record
        if record["textHash"]:
            title = record["title"].removesuffix(place_in_title(record["title"])).lower()
            same = (record["companyKey"], record["type"], title)
            groups[(*same, record["textHash"])].append(key)

    kept = dict(jobs)
    merged: set[str] = set()
    for keys in groups.values():
        if len(keys) == 1:
            continue
        first, *others = sorted(keys, key=lambda key: (key not in tracked, key))
        record = kept[first].record
        for key in others:
            other = kept.pop(key).record
            merged.add(key)
            record["locations"] += [p for p in other["locations"] if p not in record["locations"]]
            record["flags"] = sorted({*record["flags"], *other["flags"]})
            record["region"] = (
                "US" if "US" in (record["region"], other["region"]) else record["region"]
            )
            record["deadline"] = min(
                filter(None, (record["deadline"], other["deadline"])), default=None
            )
        record["otherKeys"] = sorted({*record["otherKeys"], *others})
    return kept, merged
