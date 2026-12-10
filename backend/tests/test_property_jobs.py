# covers: ARC-011, CON-031
"""Property tests for the job state machine: any walk follows the rules, nothing leaves a final state."""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from app.models.content import JOB_KINDS, JOB_STATES
from app.services.content.job_states import FINAL, PATHS, can_move

KINDS = st.sampled_from(JOB_KINDS)
STATES = st.sampled_from(JOB_STATES)


def expected(kind: str, current: str, target: str) -> bool:
    """The rule written out independently of the table."""
    path = PATHS[kind]
    if current not in path or current in FINAL or current == target:
        return False
    if target == "failed":
        return True
    if target == "queued":
        return current != "queued"
    return path.index(current) + 1 < len(path) and path[path.index(current) + 1] == target


@given(KINDS, STATES, STATES)
def test_the_table_is_the_rule(kind: str, current: str, target: str) -> None:
    assert can_move(kind, current, target) == expected(kind, current, target)


@given(st.text(max_size=20), st.text(max_size=20), st.text(max_size=20))
def test_unknown_names_never_move_and_never_raise(kind: str, current: str, target: str) -> None:
    if kind in JOB_KINDS and current in JOB_STATES and target in JOB_STATES:
        return
    assert can_move(kind, current, target) is False


@given(KINDS, st.lists(STATES, max_size=40))
def test_any_walk_of_allowed_moves_stays_on_the_path_and_finals_absorb(kind: str, targets: list[str]) -> None:
    state = "queued"
    for target in targets:
        if can_move(kind, state, target):
            state = target
        assert state in PATHS[kind] or state == "failed"
    if state in FINAL:
        assert not any(can_move(kind, state, t) for t in JOB_STATES)
    else:
        # From any unfinished state the job can still finish or fail.
        assert can_move(kind, state, "failed")
        walk = state if state != "queued" else PATHS[kind][0]
        while walk != "done":
            nxt = PATHS[kind][PATHS[kind].index(walk) + 1]
            assert can_move(kind, walk, nxt)
            walk = nxt
