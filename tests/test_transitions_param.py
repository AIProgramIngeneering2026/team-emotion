"""Параметризованная таблица переходов Job (пункт 5.2).

Проверяем КАЖДУЮ пару состояний (from → to): разрешённые по ALLOWED проходят,
все остальные дают InvalidTransition. Это защищает таблицу переходов от регресса —
если кто-то случайно откроет лишний переход, тест упадёт.
"""
import pytest

from autocheck.core.check import ALLOWED, FINAL, Check, Status
from autocheck.core.errors import InvalidTransition

ALL = list(Status)
# матрица всех пар состояний с ожиданием: разрешён переход или нет
CASES = [(src, dst, dst in ALLOWED[src]) for src in ALL for dst in ALL]


def _check_in(state: Status) -> Check:
    # Arrange: Проверка в заданном исходном состоянии
    c = Check(repo="org/repo", pr_number=1, checks=("structure",))
    c.status = state
    return c


@pytest.mark.parametrize("src, dst, allowed", CASES, ids=[f"{s.value}->{d.value}" for s, d, _ in CASES])
def test_move_follows_allowed_table(src, dst, allowed):
    c = _check_in(src)
    if allowed:
        # Act + Assert: разрешённый переход проходит и меняет состояние
        c._move(dst)
        assert c.status is dst
    else:
        # Act + Assert: запрещённый переход отклоняется, состояние не меняется
        with pytest.raises(InvalidTransition):
            c._move(dst)
        assert c.status is src


@pytest.mark.parametrize("state", list(FINAL), ids=[s.value for s in FINAL])
def test_final_states_allow_no_transition(state):
    c = _check_in(state)
    for dst in ALL:
        with pytest.raises(InvalidTransition):
            c._move(dst)


@pytest.mark.parametrize("state", list(FINAL), ids=[s.value for s in FINAL])
def test_is_final_true_for_final_states(state):
    assert _check_in(state).is_final


@pytest.mark.parametrize("state", [Status.QUEUED, Status.RUNNING], ids=["queued", "running"])
def test_is_final_false_for_live_states(state):
    assert not _check_in(state).is_final
