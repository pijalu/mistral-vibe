"""Tests for the durable goal queue store."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from vibe.app_server._goal_queue import GoalQueueStore, UpcomingGoalInput


def _store(tmp_path: Path) -> GoalQueueStore:
    return GoalQueueStore(tmp_path / "upcoming-goals.json")


def _input(objective: str) -> UpcomingGoalInput:
    return UpcomingGoalInput(objective=objective)


def test_empty_queue(tmp_path: Path) -> None:
    store = _store(tmp_path)
    assert store.read() == []
    assert len(store) == 0


@pytest.mark.asyncio
async def test_append_adds_to_back(tmp_path: Path) -> None:
    store = _store(tmp_path)
    await store.append(_input("First"), now_ms=1)
    await store.append(_input("Second"), now_ms=2)
    goals = store.read()
    assert len(goals) == 2
    assert goals[0].objective == "First"
    assert goals[1].objective == "Second"


@pytest.mark.asyncio
async def test_update_changes_fields_and_preserves_id(tmp_path: Path) -> None:
    store = _store(tmp_path)
    await store.append(_input("A"), now_ms=1)
    goal_id = store.read()[0].id

    goals, updated = await store.update(goal_id, {"objective": "B"}, now_ms=2)

    assert updated is not None
    assert updated.id == goal_id
    assert updated.objective == "B"
    assert updated.updated_at_ms == 2
    assert goals[0].objective == "B"


@pytest.mark.asyncio
async def test_update_unknown_id_returns_none(tmp_path: Path) -> None:
    store = _store(tmp_path)
    await store.append(_input("A"), now_ms=1)

    goals, updated = await store.update("nope", {"objective": "B"}, now_ms=2)

    assert updated is None
    assert goals[0].objective == "A"


@pytest.mark.asyncio
async def test_enqueue_mints_a_goal_prefixed_id(tmp_path: Path) -> None:
    store = _store(tmp_path)
    await store.append(_input("A"), now_ms=1)

    assert store.read()[0].id.startswith("goal-")


@pytest.mark.asyncio
async def test_enqueue_preserves_a_given_id(tmp_path: Path) -> None:
    store = _store(tmp_path)
    await store.append(UpcomingGoalInput(objective="A", goal_id="goal-kept"), now_ms=1)

    assert store.read()[0].id == "goal-kept"


@pytest.mark.asyncio
async def test_prepend_adds_to_front(tmp_path: Path) -> None:
    store = _store(tmp_path)
    await store.append(_input("First"), now_ms=1)
    await store.prepend(_input("Urgent"), now_ms=2)
    goals = store.read()
    assert goals[0].objective == "Urgent"
    assert goals[1].objective == "First"


@pytest.mark.asyncio
async def test_remove_by_id(tmp_path: Path) -> None:
    store = _store(tmp_path)
    await store.append(_input("First"), now_ms=1)
    await store.append(_input("Second"), now_ms=2)
    goals = store.read()
    _remaining, removed = await store.remove(goals[0].id)
    assert removed is not None
    assert removed.objective == "First"
    assert len(store.read()) == 1


@pytest.mark.asyncio
async def test_remove_unknown_id_is_noop(tmp_path: Path) -> None:
    store = _store(tmp_path)
    await store.append(_input("First"), now_ms=1)
    remaining, removed = await store.remove("nonexistent")
    assert removed is None
    assert len(remaining) == 1


@pytest.mark.asyncio
async def test_move_up_and_down(tmp_path: Path) -> None:
    store = _store(tmp_path)
    await store.append(_input("A"), now_ms=1)
    await store.append(_input("B"), now_ms=2)
    await store.append(_input("C"), now_ms=3)
    goals = store.read()
    await store.move(goals[2].id, "up")
    assert [g.objective for g in store.read()] == ["A", "C", "B"]
    await store.move(goals[0].id, "down")
    assert [g.objective for g in store.read()] == ["C", "A", "B"]


@pytest.mark.asyncio
async def test_promote_to_front(tmp_path: Path) -> None:
    store = _store(tmp_path)
    await store.append(_input("A"), now_ms=1)
    await store.append(_input("B"), now_ms=2)
    await store.append(_input("C"), now_ms=3)
    goals = store.read()
    await store.promote_to_front(goals[2].id)
    assert [g.objective for g in store.read()] == ["C", "A", "B"]
    assert store.read()[0].id == goals[2].id


@pytest.mark.asyncio
async def test_pop_front(tmp_path: Path) -> None:
    store = _store(tmp_path)
    await store.append(_input("A"), now_ms=1)
    await store.append(_input("B"), now_ms=2)
    head = await store.pop_front()
    assert head is not None
    assert head.objective == "A"
    assert len(store.read()) == 1


@pytest.mark.asyncio
async def test_pop_front_empty(tmp_path: Path) -> None:
    store = _store(tmp_path)
    assert await store.pop_front() is None


@pytest.mark.asyncio
async def test_clear(tmp_path: Path) -> None:
    store = _store(tmp_path)
    await store.append(_input("A"), now_ms=1)
    await store.append(_input("B"), now_ms=2)
    await store.clear()
    assert store.read() == []


@pytest.mark.asyncio
async def test_set_handover(tmp_path: Path) -> None:
    store = _store(tmp_path)
    await store.append(_input("A"), now_ms=1)
    goal_id = store.read()[0].id
    await store.set_handover(goal_id, "Previous goal completed X")
    assert store.read()[0].handover == "Previous goal completed X"


@pytest.mark.asyncio
async def test_restore_puts_back_at_front(tmp_path: Path) -> None:
    store = _store(tmp_path)
    await store.append(_input("A"), now_ms=1)
    await store.append(_input("B"), now_ms=2)
    goals = store.read()
    _remaining, removed = await store.remove(goals[0].id)
    assert removed is not None
    await store.restore(removed)
    assert [g.objective for g in store.read()] == ["A", "B"]


@pytest.mark.asyncio
async def test_persistence_round_trip(tmp_path: Path) -> None:
    store = _store(tmp_path)
    await store.append(
        UpcomingGoalInput(
            objective="Persist me",
            completion_criterion="Tests pass",
            verify_command="make test",
        ),
        now_ms=1,
    )
    store2 = _store(tmp_path)
    goals = store2.read()
    assert len(goals) == 1
    assert goals[0].objective == "Persist me"
    assert goals[0].completion_criterion == "Tests pass"
    assert goals[0].verify_command == "make test"


@pytest.mark.asyncio
async def test_preserves_fields_through_operations(tmp_path: Path) -> None:
    store = _store(tmp_path)
    await store.append(
        UpcomingGoalInput(
            objective="Full goal",
            completion_criterion="Criterion",
            verify_command="make test",
            verify_timeout_ms=60_000,
            fresh_context=False,
            handover="From predecessor",
            name="happy.fox",
        ),
        now_ms=1,
    )
    goal = store.read()[0]
    assert goal.completion_criterion == "Criterion"
    assert goal.verify_command == "make test"
    assert goal.verify_timeout_ms == 60_000
    assert goal.fresh_context is False
    assert goal.handover == "From predecessor"
    assert goal.name == "happy.fox"


@pytest.mark.asyncio
async def test_new_fields_round_trip(tmp_path: Path) -> None:
    store = _store(tmp_path)
    await store.append(
        UpcomingGoalInput(
            objective="Budgeted",
            token_budget=50_000,
            cost_budget_usd=2.5,
            verify_disabled=True,
            pause_after_complete=True,
            kind="unblock",
        ),
        now_ms=1,
    )
    goal = store.read()[0]
    assert goal.token_budget == 50_000
    assert goal.cost_budget_usd == 2.5
    assert goal.verify_disabled is True
    assert goal.pause_after_complete is True
    assert goal.kind == "unblock"

    loaded = _store(tmp_path).read()[0]
    assert loaded.token_budget == 50_000
    assert loaded.cost_budget_usd == 2.5
    assert loaded.verify_disabled is True
    assert loaded.pause_after_complete is True
    assert loaded.kind == "unblock"


@pytest.mark.asyncio
async def test_new_fields_default_when_unset(tmp_path: Path) -> None:
    store = _store(tmp_path)
    await store.append(_input("Plain"), now_ms=1)
    goal = store.read()[0]
    assert goal.token_budget is None
    assert goal.cost_budget_usd is None
    assert goal.verify_disabled is False
    assert goal.pause_after_complete is False
    assert goal.kind == ""


@pytest.mark.asyncio
async def test_prepend_preserves_new_fields(tmp_path: Path) -> None:
    store = _store(tmp_path)
    await store.prepend(
        UpcomingGoalInput(
            objective="Urgent",
            token_budget=1_000,
            cost_budget_usd=0.5,
            verify_disabled=True,
            pause_after_complete=True,
            kind="unblock",
        ),
        now_ms=1,
    )
    goal = _store(tmp_path).read()[0]
    assert goal.token_budget == 1_000
    assert goal.cost_budget_usd == 0.5
    assert goal.verify_disabled is True
    assert goal.pause_after_complete is True
    assert goal.kind == "unblock"


@pytest.mark.parametrize(
    "content",
    ["{not valid json", json.dumps({"version": 1, "goals": [{"id": "upcoming-x"}]})],
)
def test_corrupt_file_is_quarantined(tmp_path: Path, content: str) -> None:
    path = tmp_path / "upcoming-goals.json"
    path.write_text(content)
    store = GoalQueueStore(path)
    assert store.read() == []
    assert len(store) == 0
    assert not path.exists()
    quarantined = list(tmp_path.glob("upcoming-goals.corrupt-*.json"))
    assert len(quarantined) == 1
    assert quarantined[0].read_text() == content


@pytest.mark.asyncio
async def test_queue_usable_after_quarantine(tmp_path: Path) -> None:
    path = tmp_path / "upcoming-goals.json"
    path.write_text("{not valid json")
    store = GoalQueueStore(path)
    assert store.read() == []
    await store.append(_input("Fresh"), now_ms=1)
    assert [g.objective for g in store.read()] == ["Fresh"]
    assert [g.objective for g in GoalQueueStore(path).read()] == ["Fresh"]


def test_newer_version_file_is_quarantined(tmp_path: Path) -> None:
    path = tmp_path / "upcoming-goals.json"
    path.write_text(
        json.dumps({
            "version": 999,
            "goals": [
                {
                    "id": "upcoming-abc",
                    "objective": "From the future",
                    "createdAtMs": 1,
                    "updatedAtMs": 1,
                }
            ],
        })
    )
    store = GoalQueueStore(path)
    assert store.read() == []
    assert not path.exists()
    quarantined = list(tmp_path.glob("upcoming-goals.corrupt-*.json"))
    assert len(quarantined) == 1
    assert json.loads(quarantined[0].read_text())["version"] == 999


@pytest.mark.asyncio
async def test_persistent_callable_evaluated_per_save(tmp_path: Path) -> None:
    path = tmp_path / "upcoming-goals.json"
    flag = {"on": False}

    def persistent() -> bool:
        return flag["on"]

    store = GoalQueueStore(path, persistent=persistent)
    await store.append(_input("Volatile"), now_ms=1)
    assert not path.exists()

    flag["on"] = True
    await store.append(_input("Durable"), now_ms=2)
    assert path.exists()
    assert [g.objective for g in GoalQueueStore(path).read()] == ["Volatile", "Durable"]


@pytest.mark.asyncio
async def test_persistent_callable_evaluated_at_load(tmp_path: Path) -> None:
    path = tmp_path / "upcoming-goals.json"
    await _store(tmp_path).append(_input("Saved"), now_ms=1)

    skipping = GoalQueueStore(path, persistent=lambda: False)
    assert skipping.read() == []

    reading = GoalQueueStore(path, persistent=lambda: True)
    assert [g.objective for g in reading.read()] == ["Saved"]


@pytest.mark.asyncio
async def test_on_change_fires_with_the_whole_queue_on_each_mutation(
    tmp_path: Path,
) -> None:
    seen: list[list[str]] = []
    store = GoalQueueStore(
        tmp_path / "upcoming-goals.json",
        on_change=lambda goals: seen.append([g.objective for g in goals]),
    )
    await store.append(_input("A"), now_ms=1)
    await store.append(_input("B"), now_ms=2)
    goal_id = store.read()[0].id
    await store.move(goal_id, "down")
    await store.update(goal_id, {"objective": "A2"}, now_ms=3)
    await store.remove(goal_id)
    await store.clear()

    assert seen == [["A"], ["A", "B"], ["B", "A"], ["B", "A2"], ["B"], []]


@pytest.mark.asyncio
async def test_on_change_stays_quiet_on_noop_mutations(tmp_path: Path) -> None:
    seen: list[list[str]] = []
    store = GoalQueueStore(
        tmp_path / "upcoming-goals.json",
        on_change=lambda goals: seen.append([g.objective for g in goals]),
    )
    await store.append(_input("A"), now_ms=1)
    seen.clear()

    await store.remove("nope")
    await store.update("nope", {"objective": "B"}, now_ms=2)
    await store.move("nope", "up")
    only = store.read()[0].id
    await store.move(only, "up")
    await store.pop_front()
    await store.pop_front()
    await store.clear()

    # Only the pop that emptied the queue moved it; the rest were no-ops.
    assert seen == [[]]


def test_read_stored_queue_is_best_effort(tmp_path: Path) -> None:
    from vibe.app_server._goal_queue import read_stored_queue

    path = tmp_path / "upcoming-goals.json"
    assert read_stored_queue(path) == []

    path.write_text("not json")
    assert read_stored_queue(path) == []


@pytest.mark.asyncio
async def test_read_stored_queue_reads_a_saved_queue(tmp_path: Path) -> None:
    from vibe.app_server._goal_queue import read_stored_queue

    path = tmp_path / "upcoming-goals.json"
    await GoalQueueStore(path).append(_input("Saved"), now_ms=1)
    assert [g.objective for g in read_stored_queue(path)] == ["Saved"]
