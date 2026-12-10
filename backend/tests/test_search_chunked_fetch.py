"""Option C validation: `_light_fetch_chunked` (built, not yet wired into
`execute_search` — see its docstring in search.py) must return the same
combined object set the current single-fetch path would, by construction:
one call per day-window plus a no-date bucket and a stale (older-than-window)
bucket, merged with no gaps or duplicates, and every call's filter carries
the caller's original filters ANDed with that window's date bound."""

from __future__ import annotations

from typing import Any

from weaviate.collections.classes.filters import _Operator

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


def test_chunked_fetch_routes_each_window_to_the_right_filter_clause():
    """Multi-lens review (QA lens): the previous tests only checked call
    COUNTS, never which filter clause each call actually received — a bug
    that mis-routed a window to the wrong branch would have passed all of
    them. With filters=None, `combined_filter` is the real (unwrapped)
    weaviate Filter object, so its real operator type is inspectable."""
    coll = _RecordingCollection()
    search._light_fetch_chunked(coll, filters=None, retention_days=1)

    is_null = [f for f in coll.calls if getattr(f, "operator", None) == _Operator.IS_NULL]
    less_than_only = [f for f in coll.calls if getattr(f, "operator", None) == _Operator.LESS_THAN]
    compound = [f for f in coll.calls if getattr(f, "operator", None) == _Operator.AND]  # day-window _FilterAnd

    assert len(is_null) == 1  # exactly the no-date bucket
    assert len(less_than_only) == 1  # exactly the stale bucket (a bare less_than, not ANDed)
    assert len(compound) == 2  # the 2 day-windows (retention_days=1), each a range AND


def test_chunked_fetch_isolates_one_window_failure():
    """One window's transient failure must not lose every OTHER window's
    real results — matches _fetch_one_facet's best-effort pattern. Without
    the try/except this raises out of `_light_fetch_chunked` entirely and
    every window's results (not just the failing one) are lost.

    Fails deterministically by filter identity (the no-date bucket's
    IS_NULL clause), not by call order/count — concurrent threads give no
    guarantee which task's fetch_objects call actually runs first, so an
    order-based trigger would make this test flaky."""

    class _FlakyCollection(_RecordingCollection):
        class _Query(_RecordingCollection._Query):
            def fetch_objects(self, *, filters: Any, limit: int, return_properties: list[str]) -> _FakeResult:
                self._outer.calls.append(filters)
                if getattr(filters, "operator", None) == _Operator.IS_NULL:
                    raise RuntimeError("simulated transient Weaviate failure")
                return _FakeResult([_FakeObj(f"job-{len(self._outer.calls)}")])

        @property
        def query(self) -> _FlakyCollection._Query:
            return _FlakyCollection._Query(self)

    coll = _FlakyCollection()
    result = search._light_fetch_chunked(coll, filters=None, retention_days=1)
    # retention_days=1 -> 4 tasks; the no-date bucket fails and contributes
    # nothing, the other 3 still return their fake job each.
    assert len(coll.calls) == 4
    assert len(result) == 3


def test_chunked_fetch_retention_days_zero_produces_at_least_one_window():
    """Boundary value: retention_days=0 must not produce zero windows (which
    would make `windows[0][0]` — the stale-bucket cutoff — raise IndexError)."""
    coll = _RecordingCollection()
    result = search._light_fetch_chunked(coll, filters=None, retention_days=0)
    assert len(coll.calls) >= 3  # at least 1 day-window + no-date + stale
    assert len(result) == len(coll.calls)
