"""Shared per-domain pacing on CompliantHttpClient.

Regression coverage for the Workday 429 storm: multiple client instances
(one per parallel worker thread) must pace against the SAME domain clock,
not their own — and repeated 429/503s must trigger a shared cooldown that
slows every caller, not just the retry loop that saw them.
"""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import httpx

from jobscout.adapters.base import CompliantHttpClient


def _fresh_client() -> CompliantHttpClient:
    """A client with an empty blocklist and clean shared pacing state."""
    c = CompliantHttpClient(blocklist_path="__does_not_exist__.yaml")
    CompliantHttpClient._shared_last_request.clear()
    CompliantHttpClient._shared_429_streak.clear()
    CompliantHttpClient._shared_cooldown_until.clear()
    return c


def test_rate_limit_shared_across_instances():
    """Two separate client instances hitting the same domain must still
    respect one combined N-second clock, not two independent ones."""
    a = _fresh_client()
    b = _fresh_client()
    domain = "example-shared.test"

    start = time.monotonic()
    a._rate_limit(domain, delay=0.2)  # first call, no wait
    b._rate_limit(domain, delay=0.2)  # second call, same domain, different instance
    elapsed = time.monotonic() - start

    assert elapsed >= 0.18, "second instance did not wait for the first instance's slot"


def test_rate_limit_independent_domains_dont_wait():
    a = _fresh_client()
    start = time.monotonic()
    a._rate_limit("domain-one.test", delay=0.5)
    a._rate_limit("domain-two.test", delay=0.5)
    elapsed = time.monotonic() - start
    assert elapsed < 0.1, "unrelated domains should never pace against each other"


def test_cooldown_escalates_after_repeated_429():
    a = _fresh_client()
    domain = "flaky.test"
    a._note_response(domain, 429)
    assert domain not in CompliantHttpClient._shared_cooldown_until, "one 429 should not yet trigger cooldown"
    a._note_response(domain, 429)
    assert domain in CompliantHttpClient._shared_cooldown_until, "two consecutive 429s must trigger a shared cooldown"


def test_cooldown_resets_on_success():
    a = _fresh_client()
    domain = "recovers.test"
    a._note_response(domain, 429)
    a._note_response(domain, 200)
    assert CompliantHttpClient._shared_429_streak.get(domain, 0) == 0


def test_cooldown_remaining_matches_active_cooldown():
    """_cooldown_remaining is what closes the gap where a thread's own
    per-attempt backoff sleep ignored a cooldown a DIFFERENT thread's
    failure just triggered mid-retry."""
    a = _fresh_client()
    domain = "storm.test"
    assert a._cooldown_remaining(domain) == 0.0, "no cooldown yet"
    a._note_response(domain, 429)
    a._note_response(domain, 429)  # streak hits 2 -> cooldown triggers
    remaining = a._cooldown_remaining(domain)
    assert 0.0 < remaining <= CompliantHttpClient._COOLDOWN_SECONDS


def test_retry_backoff_respects_cooldown_over_jitter(monkeypatch):
    """A thread mid-retry must sleep at least the domain's remaining
    cooldown, even if a randomized jitter draw would have been shorter —
    the actual gap a burst of concurrent 429s could otherwise slip through."""
    a = _fresh_client()
    domain = "example-shared.test"  # matches http://example-shared.test/x below
    sleeps: list[float] = []
    monkeypatch.setattr(time, "sleep", lambda s: sleeps.append(s))
    monkeypatch.setattr("random.uniform", lambda lo, hi: 0.01)  # tiny jitter draw

    # Pre-arm a 5s cooldown, well above the tiny jitter draw above and below
    # the first backoff step (2s), so max(jitter, cooldown) must pick cooldown.
    with CompliantHttpClient._shared_lock:
        CompliantHttpClient._shared_cooldown_until[domain] = time.monotonic() + 5.0

    responses = iter([
        SimpleNamespace(status_code=429, request=None),
        SimpleNamespace(status_code=200, request=None),
    ])
    monkeypatch.setattr(a._session, "request", lambda *a2, **k2: next(responses))

    a._send("GET", f"http://{domain}/x", api_source=True)  # skip robots.txt's real network fetch

    assert sleeps, "no backoff sleep was recorded"
    assert sleeps[0] >= 4.9, f"expected the cooldown (~5s) to win over the jitter draw (0.01s), got {sleeps[0]}"


def test_rate_limit_honors_cooldown_when_elapsed_exceeds_delay():
    """Regression for a cooldown-math bug: the old formula computed
    `cooldown_until - now + delay - elapsed`, which wrongly re-subtracted
    `elapsed` from a value already relative to `now`. Once `elapsed` grew
    past `delay` (e.g. a worker asleep through its own multi-second backoff,
    easily longer than the domain delay), that formula could return ~0 —
    firing immediately into a domain still mid-cooldown. Scaled-down numbers
    (0.4s wait, not 25s) so this stays a fast unit test; the ratio of
    elapsed:delay:cooldown is what reproduces the bug, not the absolute size."""
    a = _fresh_client()
    domain = "storm2.test"
    now = time.monotonic()
    with CompliantHttpClient._shared_lock:
        CompliantHttpClient._shared_last_request[domain] = now - 0.8  # elapsed=0.8s
        CompliantHttpClient._shared_cooldown_until[domain] = now + 0.4  # 0.4s of cooldown left

    start = time.monotonic()
    a._rate_limit(domain, delay=0.05)  # delay (0.05s) << elapsed (0.8s): old formula returned ~0
    elapsed_wait = time.monotonic() - start

    assert elapsed_wait >= 0.35, f"expected ~0.4s wait for the active cooldown, got {elapsed_wait:.2f}s"


def test_rate_limit_concurrent_threads_never_skip_the_slot():
    """The actual race the 'reserve the slot now, before sleeping' logic
    exists to close: several REAL threads (not sequential calls in one
    thread) hitting the same domain at once must still each get a distinct,
    non-overlapping slot — proving the lock genuinely serializes the
    check-then-reserve step under real concurrency, not just when called
    sequentially from a single thread."""
    a = _fresh_client()
    domain = "concurrent.test"
    delay = 0.1
    n_threads = 6
    slots: list[float] = []
    lock = threading.Lock()
    barrier = threading.Barrier(n_threads)

    def worker():
        barrier.wait()  # maximize actual overlap at the moment of the race
        a._rate_limit(domain, delay=delay)
        with lock:
            slots.append(time.monotonic())

    threads = [threading.Thread(target=worker) for _ in range(n_threads)]
    start = time.monotonic()
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)

    assert len(slots) == n_threads, "not every thread completed its rate-limited call"
    total_elapsed = max(slots) - start
    # n_threads-1 gaps of `delay` must have elapsed if every thread truly got
    # its own distinct slot; a lost race (two threads reading the same "last"
    # timestamp and both proceeding) would finish in roughly one delay's time
    # instead of (n_threads-1) delays.
    assert total_elapsed >= (n_threads - 1) * delay * 0.8, (
        f"expected >= {(n_threads - 1) * delay * 0.8:.2f}s spread across {n_threads} "
        f"threads, got {total_elapsed:.2f}s — a race let threads skip their slot"
    )


def test_note_response_treats_request_errors_as_failures():
    """A domain failing via timeouts/connection errors (overloaded enough to
    not even send a response) must feed the same shared streak/cooldown as an
    actual 429/503 — otherwise every thread keeps hammering it on the normal
    per-attempt schedule, the exact overload scenario the cooldown exists
    for, just reached via a different failure path."""
    a = _fresh_client()
    domain = "timeouts.test"
    responses = iter([
        httpx.ConnectTimeout("boom"),
        httpx.ConnectTimeout("boom"),
        SimpleNamespace(status_code=200, request=None),
    ])

    def _fake_request(*_a, **_k):
        r = next(responses)
        if isinstance(r, Exception):
            raise r
        return r

    import jobscout.adapters.base as base_mod
    orig_sleep = time.sleep
    base_mod.time.sleep = lambda _s: None  # skip real backoff sleeps in this test
    try:
        object.__setattr__(a._session, "request", _fake_request)
        a._send("GET", f"http://{domain}/x", api_source=True)
    finally:
        base_mod.time.sleep = orig_sleep

    assert domain in CompliantHttpClient._shared_cooldown_until, (
        "two consecutive connection-error attempts on the same domain must "
        "trigger the shared cooldown, same as two consecutive 429s"
    )
