"""Recent RSS evidence survives simultaneous writers without changing its cap."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import threading

import pytest

from src.db import image_translate_queue_pg as st
from src.utils import render_worker as RW


@pytest.fixture
def store(monkeypatch):
    data = {"rows": []}
    lock = threading.Lock()
    reads = threading.Barrier(2)

    def state_get(key):
        assert key == "rss:recent"
        with lock:
            snapshot = deepcopy(data)
        # Old read-then-write code gives both writers the same snapshot.
        reads.wait(timeout=5)
        return snapshot

    def state_set(key, value):
        assert key == "rss:recent"
        with lock:
            data.clear()
            data.update(deepcopy(value))

    def state_update(key, change):
        assert key == "rss:recent"
        with lock:
            value = change(deepcopy(data))
            data.clear()
            data.update(deepcopy(value))
            return deepcopy(value)

    monkeypatch.setattr(st, "state_get", state_get)
    monkeypatch.setattr(st, "state_set", state_set)
    monkeypatch.setattr(st, "state_update", state_update)
    return data


def test_simultaneous_market_and_job_records_both_survive(store):
    original = {"kind": "render", "at": "before", "peak_mb": 123}
    store["rows"] = [deepcopy(original)]
    first = {"kind": "pv_markets", "job": "job-a", "checks_started": 6}
    second = {"kind": "pv_job", "job": "job-a", "base_mb": 100, "peak_mb": 150}
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(RW._record, row) for row in (first, second)]
        for future in futures:
            future.result(timeout=10)
    assert len(store["rows"]) == 3
    assert store["rows"][0] == original
    assert first in store["rows"] and second in store["rows"]


def test_atomic_append_keeps_only_latest_sixty_rows(store):
    original = [{"kind": "render", "n": n} for n in range(60)]
    store["rows"] = deepcopy(original)
    latest = {"kind": "pv_markets", "job": "latest", "unfinished": 0}
    RW._record(latest)
    assert store["rows"] == original[1:] + [latest]
    assert len(store["rows"]) == 60


def test_storage_failure_does_not_fail_the_product_job(monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError("test storage unavailable")
    monkeypatch.setattr(st, "state_update", fail)
    monkeypatch.setattr(st, "state_get", fail)
    assert RW._record({"kind": "pv_job", "job": "job-a"}) is None
