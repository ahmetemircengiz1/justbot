# covers: RAG-111, RAG-112
"""Properties of the routing decision: it routes only when sure, and never hides the choice."""

from __future__ import annotations

import math
import uuid

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.services.routing.router import CANDIDATES, RouteSettings, Scored, better_bot, decide, rank

SETTINGS = RouteSettings()
scores = st.one_of(
    st.none(), st.floats(min_value=-1, max_value=1), st.sampled_from([0.45, 0.6, 0.65, 0.7, 0.75, float("nan")])
)


@st.composite
def widgets(draw, *, known=st.booleans()):
    found = draw(st.lists(st.tuples(scores, known), min_size=2, max_size=8))
    return [Scored(uuid.UUID(int=n + 1), f"bot_{n}", f"Bot {n}", score, ok) for n, (score, ok) in enumerate(found)]


def usable(bot: Scored) -> bool:
    return bot.score is not None and math.isfinite(bot.score)


@given(widgets())
def test_a_question_is_routed_only_to_a_clear_best(bots) -> None:
    route = decide(bots, SETTINGS)
    assert set(route.bots) <= set(bots) and len(set(route.bots)) == len(route.bots) and route.bots
    if route.outcome == "routed":
        assert all(b.known for b in bots)
        best = route.bots[0]
        assert best.score >= SETTINGS.route
        assert all(best.score - b.score >= SETTINGS.margin for b in bots if usable(b) and b is not best)
        assert 0.0 <= route.confidence <= 1.0
    elif route.outcome == "choose":
        assert route.confidence is None
        if all(b.known for b in bots) and any(usable(b) for b in bots):
            assert len(route.bots) <= CANDIDATES
        else:  # the order says nothing: none is left out
            assert set(route.bots) == set(bots)
    else:
        assert route.bots == tuple(bots)  # the whole list is offered
        assert all(b.known for b in bots) and all(b.score < SETTINGS.floor for b in bots if usable(b))


@given(widgets(), st.randoms())
def test_the_order_of_the_bots_never_changes_whether_or_where_it_is_routed(bots, random) -> None:
    shuffled = list(bots)
    random.shuffle(shuffled)
    first, second = decide(bots, SETTINGS), decide(shuffled, SETTINGS)
    assert first.outcome == second.outcome
    if first.outcome == "routed":
        assert first.bots[0] == second.bots[0]


@given(widgets())
def test_the_likeliest_come_first(bots) -> None:
    ranked = rank(bots)
    assert sorted(b.public_id for b in ranked) == sorted(b.public_id for b in bots)
    values = [b.score for b in ranked if usable(b)]
    assert values == sorted(values, reverse=True)
    assert all(usable(b) for b in ranked[: len(values)])


@given(widgets(), st.booleans())
def test_a_suggestion_is_never_the_current_bot_and_always_a_better_match(bots, unanswered) -> None:
    current = bots[0]
    found = better_bot(bots, current.bot_id, SETTINGS, unanswered=unanswered)
    if found is not None:
        assert found.bot_id != current.bot_id and found.score >= SETTINGS.route
        if usable(current):
            assert found.score > current.score
            assert unanswered or found.score - current.score >= SETTINGS.switch
        else:
            assert unanswered


@pytest.mark.parametrize(
    "values", [(0.4, 0.05, 0.5, 0.1), (0.6, 0.0, 0.4, 0.1), (0.6, 0.05, 0.4, 0.0), (1.1, 0.05, 0.4, 0.1)]
)
def test_contradicting_thresholds_are_refused(values) -> None:
    with pytest.raises(ValueError):
        RouteSettings(*values)


def test_a_bot_without_a_profile_is_left_only_when_it_could_not_answer() -> None:
    current = Scored(uuid.uuid4(), "bot_a", "A", None, known=False)
    other = Scored(uuid.uuid4(), "bot_b", "B", 0.99)
    assert better_bot([current, other], current.bot_id, SETTINGS, unanswered=True) is other  # RAG-112
    assert better_bot([current, other], current.bot_id, SETTINGS, unanswered=False) is None
