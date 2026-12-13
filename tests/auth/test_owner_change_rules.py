"""The pure rules of ending owner access (epic E16, docs/API.md section 7): who may propose,
confirm and reject, the absence of a chairman and the board of one."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from src.modules.auth.policies import (
    ActorRule,
    confirm_rule,
    is_absent,
    other_confirmer_exists,
    proposer_rule,
    reject_rule,
)
from src.modules.property.schemas import BoardMemberDTO, BuildingRole

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
CHAIR, CHAIR_2, BOARD, OUTSIDER = (uuid.uuid4() for _ in range(4))


def member(user_id, role, days_ago: int | None = 1) -> BoardMemberDTO:
    last = None if days_ago is None else NOW - timedelta(days=days_ago)
    return BoardMemberDTO(user_id=user_id, building_role=role, last_active_at=last)


BOARD_OF_THREE = [
    member(CHAIR, BuildingRole.CHAIRMAN),
    member(CHAIR_2, BuildingRole.CHAIRMAN),
    member(BOARD, BuildingRole.BOARD),
]


@pytest.mark.parametrize(
    ("last_days_ago", "absent"), [(None, False), (29, False), (30, False), (31, True)]
)
def test_absence_is_more_than_thirty_days_and_no_record_is_never_absent(
    last_days_ago: int | None, absent: bool
) -> None:
    last = None if last_days_ago is None else NOW - timedelta(days=last_days_ago, seconds=1)
    if last_days_ago == 30:
        last = NOW - timedelta(days=30)
    assert is_absent(last, NOW) is absent


def test_a_chairman_proposes_and_a_board_member_only_in_their_place() -> None:
    assert proposer_rule(CHAIR, BOARD_OF_THREE, set(), NOW) == ActorRule.OK
    assert proposer_rule(BOARD, BOARD_OF_THREE, set(), NOW) == ActorRule.PROPOSER_NOT_ALLOWED
    assert proposer_rule(OUTSIDER, BOARD_OF_THREE, set(), NOW) == ActorRule.FORBIDDEN
    # Both chairmen parties, or one a party and the other absent: the board member proposes.
    assert proposer_rule(BOARD, BOARD_OF_THREE, {CHAIR, CHAIR_2}, NOW) == ActorRule.OK
    absent = [
        member(CHAIR, BuildingRole.CHAIRMAN),
        member(CHAIR_2, BuildingRole.CHAIRMAN, days_ago=40),
        member(BOARD, BuildingRole.BOARD),
    ]
    assert proposer_rule(BOARD, absent, {CHAIR}, NOW) == ActorRule.OK
    assert proposer_rule(BOARD, absent, set(), NOW) == ActorRule.PROPOSER_NOT_ALLOWED


def test_a_party_never_proposes_unless_the_only_board_member_is_that_chairman() -> None:
    assert proposer_rule(CHAIR, BOARD_OF_THREE, {CHAIR}, NOW) == ActorRule.ACTOR_IS_PARTY
    assert proposer_rule(BOARD, BOARD_OF_THREE, {BOARD, CHAIR}, NOW) == ActorRule.ACTOR_IS_PARTY
    alone = [member(CHAIR, BuildingRole.CHAIRMAN)]
    assert proposer_rule(CHAIR, alone, {CHAIR}, NOW) == ActorRule.OK_AS_PARTY


def test_a_confirmer_is_neither_the_proposer_nor_a_party() -> None:
    common = {
        "proposer": CHAIR,
        "proposer_is_party": False,
        "proposed_at": NOW,
        "proposal_mail_done": True,
        "board": BOARD_OF_THREE,
        "now": NOW,
    }
    assert confirm_rule(BOARD, parties=set(), **common) == ActorRule.OK
    assert confirm_rule(BOARD, parties={BOARD}, **common) == ActorRule.ACTOR_IS_PARTY
    assert confirm_rule(CHAIR, parties=set(), **common) == ActorRule.NOT_CONFIRMABLE_YET
    assert confirm_rule(OUTSIDER, parties=set(), **common) == ActorRule.FORBIDDEN
    assert reject_rule(CHAIR, proposer=CHAIR, board=BOARD_OF_THREE, parties=set()) == (
        ActorRule.FORBIDDEN
    )
    assert reject_rule(BOARD, proposer=CHAIR, board=BOARD_OF_THREE, parties=set()) == ActorRule.OK


def test_nobody_confirms_before_the_proposal_mail_went_out() -> None:
    """RT-04: the person hears of it before anyone can end their access, not only a board of one."""
    rule = confirm_rule(
        BOARD,
        proposer=CHAIR,
        proposer_is_party=False,
        proposed_at=NOW,
        proposal_mail_done=False,
        board=BOARD_OF_THREE,
        parties=set(),
        now=NOW,
    )
    assert rule == ActorRule.NOT_CONFIRMABLE_YET


def test_a_board_member_given_the_role_after_the_proposal_never_confirms_it() -> None:
    """RT-04: a sole chairman cannot make the second pair of eyes after proposing; a chairman
    with only such a member still waits like a board of one."""
    newcomer = BoardMemberDTO(
        user_id=BOARD,
        building_role=BuildingRole.BOARD,
        last_active_at=NOW,
        board_since=NOW + timedelta(minutes=1),
    )
    board = [member(CHAIR, BuildingRole.CHAIRMAN), newcomer]
    common = {
        "proposer": CHAIR,
        "proposer_is_party": False,
        "proposal_mail_done": True,
        "board": board,
        "parties": set(),
        "now": NOW + timedelta(days=1),
    }

    assert confirm_rule(BOARD, proposed_at=NOW, **common) == ActorRule.BOARD_ROLE_TOO_RECENT
    assert not other_confirmer_exists(CHAIR, board, set(), NOW, NOW)
    assert confirm_rule(CHAIR, proposed_at=NOW, **common) == ActorRule.NOT_CONFIRMABLE_YET
    earlier = newcomer.model_copy(update={"board_since": NOW - timedelta(days=1)})
    assert (
        confirm_rule(BOARD, proposed_at=NOW, **{**common, "board": [board[0], earlier]})
        == ActorRule.OK
    )


@pytest.mark.parametrize(
    ("days", "mail_done", "expected"),
    [
        (13, True, ActorRule.NOT_CONFIRMABLE_YET),
        (14, False, ActorRule.NOT_CONFIRMABLE_YET),
        (14, True, ActorRule.OK),
    ],
)
def test_a_board_of_one_confirms_itself_after_fourteen_days_and_the_first_mail(
    days: int, mail_done: bool, expected: ActorRule
) -> None:
    alone = [member(CHAIR, BuildingRole.CHAIRMAN)]
    rule = confirm_rule(
        CHAIR,
        proposer=CHAIR,
        proposer_is_party=False,
        proposed_at=NOW - timedelta(days=days),
        proposal_mail_done=mail_done,
        board=alone,
        parties=set(),
        now=NOW,
    )
    assert rule == expected


def test_a_sole_chairman_who_is_a_party_confirms_alone_after_the_wait() -> None:
    alone = [member(CHAIR, BuildingRole.CHAIRMAN)]
    rule = confirm_rule(
        CHAIR,
        proposer=CHAIR,
        proposer_is_party=True,
        proposed_at=NOW - timedelta(days=14),
        proposal_mail_done=True,
        board=alone,
        parties={CHAIR},
        now=NOW,
    )
    assert rule == ActorRule.OK


def test_an_absent_chairman_is_no_confirmer_so_their_substitute_waits_like_a_board_of_one() -> None:
    board = [member(CHAIR, BuildingRole.CHAIRMAN, days_ago=40), member(BOARD, BuildingRole.BOARD)]
    assert proposer_rule(BOARD, board, set(), NOW) == ActorRule.OK
    common = {
        "proposer": BOARD,
        "proposer_is_party": False,
        "board": board,
        "parties": set(),
        "now": NOW,
        "proposal_mail_done": True,
    }
    assert confirm_rule(BOARD, proposed_at=NOW - timedelta(days=13), **common) == (
        ActorRule.NOT_CONFIRMABLE_YET
    )
    assert confirm_rule(BOARD, proposed_at=NOW - timedelta(days=14), **common) == ActorRule.OK
    # The chairman who comes back may still confirm it.
    assert confirm_rule(CHAIR, proposed_at=NOW, **common) == ActorRule.OK
