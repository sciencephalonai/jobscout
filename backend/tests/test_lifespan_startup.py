"""Round 8 S3-T1: a failure while opening the SECOND store must close the
FIRST — the lifespan used to leak `weaviate_store` (observed: a
`duckdb.IOException` from a stale lock left an unclosed Weaviate socket,
Con004 warning) if `make_relational_store()` raised.
"""

from __future__ import annotations

import duckdb
import pytest
from fastapi.testclient import TestClient

import jobscout.api.main as main


class _FakeWeaviate:
    instances: list[_FakeWeaviate] = []

    def __init__(self, *a, **k) -> None:  # noqa: ANN002, ANN003
        self.closed = False
        _FakeWeaviate.instances.append(self)

    def close(self) -> None:
        self.closed = True


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    _FakeWeaviate.instances.clear()
    monkeypatch.setattr(main, "WeaviateStore", _FakeWeaviate)
    yield
    _FakeWeaviate.instances.clear()


def test_relational_store_failure_closes_weaviate_and_reraises(monkeypatch):
    def boom():
        raise duckdb.IOException("Could not set lock on file x.duckdb: Conflicting lock is held")

    monkeypatch.setattr(main, "make_relational_store", boom)

    with pytest.raises(RuntimeError, match="another process already holds its write lock"), TestClient(main.app):
        pass

    assert len(_FakeWeaviate.instances) == 1
    assert _FakeWeaviate.instances[0].closed is True


def test_non_lock_ioexception_reraised_as_is_still_closes_weaviate(monkeypatch):
    def boom():
        raise duckdb.IOException("disk full")

    monkeypatch.setattr(main, "make_relational_store", boom)

    with pytest.raises(duckdb.IOException, match="disk full"), TestClient(main.app):
        pass

    assert _FakeWeaviate.instances[0].closed is True


def test_other_exception_from_relational_store_still_closes_weaviate(monkeypatch):
    def boom():
        raise ValueError("unrelated config error")

    monkeypatch.setattr(main, "make_relational_store", boom)

    with pytest.raises(ValueError, match="unrelated config error"), TestClient(main.app):
        pass

    assert _FakeWeaviate.instances[0].closed is True


def test_close_failure_does_not_mask_the_original_startup_error(monkeypatch):
    """Round 8 F-review: `weaviate_store.close()` used to be called bare — if
    close() itself raised, it masked the real startup error (and, in the
    both-stores except block, would have skipped closing the second store)."""
    class _BadCloseWeaviate(_FakeWeaviate):
        def close(self) -> None:
            raise RuntimeError("weaviate close blew up")

    monkeypatch.setattr(main, "WeaviateStore", _BadCloseWeaviate)

    def boom():
        raise ValueError("original relational error")

    monkeypatch.setattr(main, "make_relational_store", boom)

    with pytest.raises(ValueError, match="original relational error"), TestClient(main.app):
        pass


def test_failure_after_both_stores_open_closes_both(monkeypatch):
    """Round 8 S3 per-sprint re-review: the FIRST except block (make_relational_store
    failing) was tested; the SECOND — a failure in reap_stale_runs / registry
    sync / scheduler / seed setup, i.e. after BOTH stores are already open — was
    not. This is the exact layer the original 'Con004' bug lived in."""
    class _FakeRelational:
        def __init__(self) -> None:
            self.closed = False

        def reap_stale_runs(self):
            raise RuntimeError("reap blew up")

        def close(self) -> None:
            self.closed = True

    rel = _FakeRelational()
    monkeypatch.setattr(main, "make_relational_store", lambda: rel)

    with pytest.raises(RuntimeError, match="reap blew up"), TestClient(main.app):
        pass

    assert _FakeWeaviate.instances[0].closed is True
    assert rel.closed is True


def test_safe_close_logs_and_swallows_instead_of_raising(caplog):
    class _Bad:
        def close(self) -> None:
            raise RuntimeError("boom")

    with caplog.at_level("WARNING"):
        main._safe_close(_Bad(), "x")  # must not raise
    assert any("x_close_failed" in r.getMessage() for r in caplog.records)
