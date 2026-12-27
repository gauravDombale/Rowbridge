from itertools import product
from typing import get_args

import pytest

from rowbridge.core.status import MOVES, WORKING, ImportStatus, WrongMove, check_move

ALL: tuple[ImportStatus, ...] = get_args(ImportStatus.__value__)
# Written out again on purpose, so a change of the rules has to be made in two places
ALLOWED = """
queued: profiling failed expired
profiling: mapping failed expired
mapping: waiting applying needs_mapping failed expired
waiting: mapping failed expired
applying: ready failed expired
needs_mapping: applying failed expired
ready: applying loading expired
loading: loaded partly_loaded expired
loaded: loading expired
partly_loaded: loading expired
failed: expired
expired:
"""
PAIRS = {
    (old, new)
    for line in ALLOWED.strip().splitlines()
    for old, _, news in [line.partition(":")]
    for new in news.split()
}


@pytest.mark.parametrize(("old", "new"), list(product(ALL, ALL)))
def test_every_move(old: ImportStatus, new: ImportStatus) -> None:
    if old == new or (old, new) in PAIRS:
        check_move(old, new)
    else:
        with pytest.raises(WrongMove):
            check_move(old, new)


def test_every_status_can_be_reached_and_can_expire() -> None:
    assert set(MOVES) == set(ALL)
    assert set().union(*MOVES.values()) == set(ALL) - {"queued"}
    assert all("expired" in news for old, news in MOVES.items() if old != "expired")
    assert set(ALL) > WORKING
