"""小验证：谁亏谁，由"谁的哪个动作改了什么"推出来（planner/owing.py）。没有哪条规则提到怨、愧疚、感激。不连 Neo4j。"""

from __future__ import annotations

import bearing
from owing import event, owed, undo
from test_bearing import LOG, _gone, _held, _item, _town

GOALS = {"Bob": LOG}


def _taken(by="Ada"):
    before = _town()
    after = _held(before, Axe1=by)
    return before, after, event(by, "pick_up", before, after)


def test_undoing_what_happened_gives_the_world_before():
    before, after, e = _taken()
    assert undo(after, e) == before and set(e.changes) == {("at", "Axe1"), ("held", "Axe1")}


def test_whoever_did_it_owes_and_a_bystander_does_not():
    _, now, e = _taken()
    assert owed(now, [e], "Ada", "Bob", GOALS) < 0 < owed(now, [e], "Bob", "Ada", GOALS)
    assert owed(now, [e], "Carl", "Bob", GOALS) == owed(now, [e], "Bob", "Carl", GOALS) == 0


def test_taking_what_he_has_no_use_for_costs_nothing():
    before = _town()
    now = _held(before, Cup1="Ada")
    assert owed(now, [event("Ada", "pick_up", before, now)], "Bob", "Ada", GOALS) == 0


def test_giving_it_back_settles_it():
    _, now, e = _taken()
    debt = owed(now, [e], "Bob", "Ada", GOALS)
    back = _held(now, Axe1="Bob")
    left = owed(back, [e, event("Ada", "give", now, back)], "Bob", "Ada", GOALS)
    assert debt > 50 and abs(left) <= 1, (debt, left)


def test_a_bystander_who_helps_is_owed_a_favour():
    _, now, e = _taken()
    now.objects["Axe2"] = _item("axe")
    now = _held(now, Axe2="Carl")
    helped = _held(now, Axe2="Bob")
    seen = [e, event("Carl", "give", now, helped)]
    assert owed(helped, seen, "Bob", "Carl", GOALS) < 0 < owed(helped, seen, "Carl", "Bob", GOALS)
    assert owed(helped, seen, "Bob", "Ada", GOALS) > 0, "Carl's help does not settle what Ada owes"


def test_each_keeps_their_own_account_and_it_can_be_wrong():
    before, now, e = _taken()
    assert owed(now, [], "Bob", "Ada", GOALS) == 0, "he did not see who took it"
    told = _held(before, Axe1="Carl")  # 有人跟他说是 Carl 拿的
    heard = [event("Carl", "pick_up", before, told)]
    assert owed(told, heard, "Bob", "Carl", GOALS) > 0 == owed(told, heard, "Bob", "Ada", GOALS)
    assert owed(now, [e], "Ada", "Bob", {}) == 0, "she does not know he wanted it"


def test_owing_him_she_goes_to_more_trouble_than_a_bystander():
    """斧头弄没了，Ada 和 Carl 手上的东西、对 Bob 的在意都一样：只有亏他的那个肯费事。"""
    before = _town()
    before.objects.update({f"{k}{i}": _item(k.lower()) for k in ("Stone", "Wood") for i in (1, 2)})
    before = _held(before, Stone1="Ada", Wood1="Ada", Stone2="Carl", Wood2="Carl", Axe1="Ada")
    now = _gone(before, "Axe1")
    first = _town()
    first.objects.update({k: v for k, v in before.objects.items() if k not in first.objects})
    first = _held(first, Stone1="Ada", Wood1="Ada", Stone2="Carl", Wood2="Carl")
    seen = [event("Ada", "pick_up", first, before), event("Ada", "break", before, now)]
    harm = bearing.bearing(first, now, "Bob", LOG)

    def does(who):
        debt = max(0, -owed(now, seen, who, "Bob", GOALS))
        return bearing.mend(now, who, "Bob", LOG, harm, 0.01, owe=debt)

    assert does("Ada") and not does("Carl")
