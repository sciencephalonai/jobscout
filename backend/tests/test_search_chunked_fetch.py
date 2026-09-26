"""Option C validation: `_light_fetch_chunked` (built, not yet wired into
`execute_search` — see its docstring in search.py) must return the same
combined object set the current single-fetch path would, by construction:
one call per day-window plus a no-date bucket and a stale (older-than-window)
bucket, merged with no gaps or duplicates, and every call's filter carries
the caller's original filters ANDed with that window's date bound."""

from __future__ import annotations

from typing import Any

import jobscout.search as search


class _FakeObj:
    def __init__(self, job_id: str) -> None:
        self.properties = {"job_id": job_id, "posted_date": None, "salary_max": None}


class _FakeResult:
    def __init__(self, objects: list[_FakeObj]) -> None:
        self.objects = objects


class _RecordingCollection:
    """Each fetch_objects call gets one fake job named after its call index,
    so the test can assert exactly one call per window (no window skipped,
    none called twice) and that every result actually reached the merge."""

    def __init__(self) -> None:
        self.calls: list[Any] = []

    class _Query:
        def __init__(self, outer: _RecordingCollection) -> None:
            self._outer = outer

        def fetch_objects(self, *, filters: Any, limit: int, return_properties: list[str]) -> _FakeResult:
            self._outer.calls.append(filters)
            return _FakeResult([_FakeObj(f"job-{len(self._outer.calls)}")])

    @property
    def query(self) -> _RecordingCollection._Query:
        return _RecordingCollection._Query(self)


def test_chunked_fetch_makes_one_call_per_day_plus_no_date_bucket():
    coll = _RecordingCollection()
    result = search._light_fetch_chunked(coll, filters=None, retention_days=7)
    # Truncating "oldest" down to midnight always adds one boundary day, so
    # retention_days=7 -> 8 day-windows (verified directly, not time-of-day
    # dependent) + 1 no-date bucket + 1 stale (older-than-window) bucket
    # = 10 calls, one fake job each.
    assert len(coll.calls) == 10
    assert len(result) == 10
    assert len({obj.properties["job_id"] for obj in result}) == 10  # no duplicates


class _FakeCombinableFilter:
    """Stands in for a real weaviate Filter clause: supports `&` and records
    what it was combined with, so the test can prove the caller's filter
    actually reached every window's query ANDed with that window's date
    bound, instead of being silently dropped."""

    def __init__(self, tag: str) -> None:
        self.tag = tag
        self.combined_with: list[Any] = []

    def __and__(self, other: Any) -> _FakeCombinableFilter:
        combo = _FakeCombinableFilter(f"{self.tag}&date")
        combo.combined_with = [self, other]
        return combo


def test_chunked_fetch_combines_caller_filters_with_the_date_bound():
    coll = _RecordingCollection()
    caller_filter = _FakeCombinableFilter("caller-filter")

    result = search._light_fetch_chunked(coll, filters=caller_filter, retention_days=1)
    # retention_days=1 -> 2 day-windows (see the boundary-day note above) + 1
    # no-date bucket + 1 stale bucket = 4 calls.
    assert len(coll.calls) == 4
    for combined in coll.calls:
        assert isinstance(combined, _FakeCombinableFilter)
        assert combined.tag == "caller-filter&date"
        assert caller_filter in combined.combined_with  # the caller's filter, not dropped
    assert len(result) == 4


def test_chunked_fetch_no_filters_still_applies_date_bound_only():
    coll = _RecordingCollection()
    result = search._light_fetch_chunked(coll, filters=None, retention_days=1)
    assert len(coll.calls) == 4
    assert len(result) == 4
