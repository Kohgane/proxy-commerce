"""Accepted shares must survive history pruning until they have a result."""
from copy import deepcopy

import pytest

from src.services import share_inbox as SI


@pytest.fixture
def inbox(monkeypatch):
    state = {"rows": {}}

    class Store:
        @staticmethod
        def state_update(key, change):
            assert key == SI.KEY
            value = change(deepcopy(state))
            state.clear()
            state.update(deepcopy(value))
            return deepcopy(value)

        @staticmethod
        def state_get(key):
            assert key == SI.KEY
            return deepcopy(state)

    monkeypatch.setattr(SI, "_st", lambda: Store)
    monkeypatch.setattr(SI, "KEEP", 3)
    monkeypatch.setattr(SI, "_now", lambda: "2026-12-10T08:00:00+00:00")
    return state


def row(job_id, state, at="2026-12-01T00:00:00+00:00", seller="u1"):
    return {"id": job_id, "state": state, "at": at, "started_at": at,
            "seller_id": seller, "seller_ids": [seller], "tries": 0,
            "raw": "shared product", "url": "https://example.com/product",
            "page": {"price": "14.99"}, "final_url": "https://example.com/product"}


def accept():
    return SI.accept(seller_id="u2", seller_ids={"u2"}, raw="new share",
                     url="https://example.com/new", page={"price": "20"})


@pytest.mark.parametrize("state", ["queued", "running"])
def test_full_inbox_does_not_lose_previously_accepted_work(inbox, state):
    original = {f"old-{n}": row(f"old-{n}", state) for n in range(SI.KEEP)}
    inbox["rows"] = deepcopy(original)
    new = accept()
    assert len(inbox["rows"]) == SI.KEEP + 1
    assert {k: inbox["rows"][k] for k in original} == original
    assert SI.get(new["id"]) == new


def test_prunes_oldest_finished_rows_instead_of_older_pending_work(inbox):
    pending = row("queued", "queued")
    running = row("running", "running")
    done = row("done", "done", "2026-12-02T00:00:00+00:00")
    failed = row("failed", "failed", "2026-12-03T00:00:00+00:00")
    newest = row("newest-done", "done", "2026-12-04T00:00:00+00:00")
    inbox["rows"] = {r["id"]: r for r in (pending, running, done, failed, newest)}
    new = accept()
    assert set(inbox["rows"]) == {"queued", "running", new["id"]}
    assert SI.get("queued") == pending and SI.get("running") == running


def test_keeps_newest_finished_history_and_never_mutates_survivors(inbox):
    original = {str(n): row(str(n), "done" if n % 2 else "failed",
                           f"2026-12-0{n + 1}T00:00:00+00:00") for n in range(3)}
    inbox["rows"] = deepcopy(original)
    new = accept()
    assert set(inbox["rows"]) == {"1", "2", new["id"]}
    assert SI.get("1") == original["1"] and SI.get("2") == original["2"]


def test_unknown_states_are_not_treated_as_disposable_history(inbox):
    original = {str(n): row(str(n), "future-state") for n in range(3)}
    inbox["rows"] = deepcopy(original)
    accept()
    assert {k: inbox["rows"][k] for k in original} == original


def test_retained_jobs_can_be_reclaimed_after_restart_and_stay_user_scoped(inbox, monkeypatch):
    old = {state: row(state, state) for state in ("queued", "running")}
    inbox["rows"] = {**deepcopy(old), "done": row("done", "done")}
    new = accept()
    monkeypatch.setattr(SI, "_age", lambda _: 200)
    visible = SI.for_user({"u1"})
    assert {r["id"] for r in visible["pending"]} == set(old)
    assert {r["id"] for r in SI.for_user({"u2"})["pending"]} == {new["id"]}
    assert SI.for_user({"unrelated"}) == {"pending": [], "failed": [], "recent_done": 0}
    for job_id in old:
        claimed = SI._claim(job_id)
        assert claimed["state"] == "running" and claimed["tries"] == 1
        assert claimed["raw"] == old[job_id]["raw"]
        assert claimed["page"] == old[job_id]["page"]
    monkeypatch.setattr(SI, "_age", lambda _: 0)
    assert SI._claim("running") == {}  # an active claim is still exclusive
