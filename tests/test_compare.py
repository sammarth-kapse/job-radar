from __future__ import annotations

from typing import Any

from job_radar.compare import Changes, Seen, compare
from job_radar.dedupe import merge_copies
from job_radar.state import Tracked

NOW = "2026-12-23T10:00:00+00:00"


def job(key: str, **fields: Any) -> Tracked:
    record = {
        "key": key,
        "companyKey": "acme",
        "type": "FT",
        "title": "Engineer",
        "textHash": "t1",
        "locations": ["Austin, TX"],
        "region": "US",
        "deadline": None,
        "flags": [],
        "firstSeen": NOW,
        "lastSeen": NOW,
        "otherKeys": [],
        **fields,
    }
    return Tracked(record)


def step(before: dict[str, Tracked], today: dict[str, Tracked], seen: Seen) -> Changes:
    absent = {key: seen for key in before if key not in today}
    return compare(before, today, absent=absent, skipped=set(), merged=set(), now=NOW)


def test_new_and_changed() -> None:
    before = {"a:b:1": job("a:b:1", firstSeen="2026-12-01T10:00:00+00:00")}
    today = {"a:b:1": job("a:b:1", textHash="t2"), "a:b:2": job("a:b:2")}
    found = step(before, today, Seen.ABSENT)
    assert [record["key"] for record in found.new] == ["a:b:2"]
    [(record, fields)] = found.changed
    assert fields == ["textHash"]
    assert record["firstSeen"] == "2026-12-01T10:00:00+00:00"


def test_a_job_closes_on_the_second_answer_without_it() -> None:
    first = step({"a:b:1": job("a:b:1")}, {}, Seen.ABSENT)
    assert (first.closed, list(first.open)) == ([], ["a:b:1"])
    second = step(first.open, {}, Seen.ABSENT)
    assert [record["key"] for record in second.closed] == ["a:b:1"]
    assert second.open == {}


def test_failed_requests_never_close_a_job() -> None:
    open_jobs = {"a:b:1": job("a:b:1")}
    for _ in range(10):
        found = step(open_jobs, {}, Seen.SILENT)
        assert found.closed == []
        open_jobs = found.open
    assert open_jobs["a:b:1"].misses == 0


def test_unchanged_after_a_miss_is_a_second_answer_without_it() -> None:
    first = step({"a:b:1": job("a:b:1")}, {}, Seen.ABSENT)
    assert len(step(first.open, {}, Seen.UNCHANGED).closed) == 1


def test_unchanged_keeps_a_job_that_was_there() -> None:
    before = {"a:b:1": job("a:b:1", lastSeen="2026-12-01T10:00:00+00:00")}
    found = step(before, {}, Seen.UNCHANGED)
    assert found.open["a:b:1"].record["lastSeen"] == NOW


def test_a_job_that_comes_back_starts_from_zero() -> None:
    first = step({"a:b:1": job("a:b:1")}, {}, Seen.ABSENT)
    back = step(first.open, {"a:b:1": job("a:b:1")}, Seen.ABSENT)
    assert (back.new, back.open["a:b:1"].misses) == ([], 0)


def test_new_wording_that_fails_a_gate_is_dropped_and_not_closed() -> None:
    found = compare(
        {"a:b:1": job("a:b:1")}, {}, absent={}, skipped={"a:b:1"}, merged=set(), now=NOW
    )
    assert ([r["key"] for r in found.dropped], found.closed, found.open) == (["a:b:1"], [], {})


def test_copies_that_differ_only_in_the_city_of_their_title() -> None:
    jobs = {
        f"a:b:{number}": job(f"a:b:{number}", title=f"Engineer - {city}")
        for number, city in enumerate(["Austin, TX", "Fresno, CA", "Payments"])
    }
    kept, merged = merge_copies(jobs, tracked=set())
    assert (set(kept), merged) == ({"a:b:0", "a:b:2"}, {"a:b:1"})


def test_copies_of_one_opening_become_one_record_with_every_place() -> None:
    jobs = {
        "a:b:1": job("a:b:1"),
        "a:b:2": job("a:b:2", locations=["Boston, MA"], deadline="2027-01-05T12:00:00+00:00"),
        "a:b:3": job("a:b:3", textHash="other"),
        "a:b:4": job("a:b:4", textHash=None),
        "a:b:5": job("a:b:5", textHash=None),
    }
    kept, merged = merge_copies(jobs, tracked={"a:b:2"})
    assert merged == {"a:b:1"}
    record = kept["a:b:2"].record  # The key that readers already know stays.
    assert record["locations"] == ["Boston, MA", "Austin, TX"]
    assert record["otherKeys"] == ["a:b:1"]
    assert record["deadline"] == "2027-01-05T12:00:00+00:00"
    assert set(kept) == {"a:b:2", "a:b:3", "a:b:4", "a:b:5"}
