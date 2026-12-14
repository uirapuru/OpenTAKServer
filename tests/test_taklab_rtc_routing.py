"""cot_parser doręcza sygnalizację rozmów bezpośrednich (t-x-taklab-rtc*).

Komunikat idzie wyłącznie do <dest uid> ze wspólnej grupy OTS, z podpisem
konta nadawcy (__taklab_sender), i nie zostaje w bazie. Nigdy nie idzie do
grup ani do __ANON__, także bez <dest>.
"""

import pytest
from bs4 import BeautifulSoup

from tests.test_cot_parser_origin import (  # noqa: F401 (fikstury)
    SENDER_UID,
    controller,
    deliver,
    make_event,
    published,
    sender_eud,
    stored_types,
    user_id,
)
from tests.test_sender_stamp_cot_parser import federation_user_id  # noqa: F401
from tests.test_taklab_rtc import _account

RTC = "t-x-taklab-rtc-invite"
FORGED = '<__taklab_sender username="administrator"/>'


def senders(cot):
    return [t["username"] for t in BeautifulSoup(cot, "xml").find_all("__taklab_sender")]


def _join(app, username, group_name):
    from opentakserver.extensions import db
    from opentakserver.models.Group import Group
    from opentakserver.models.GroupUser import GroupUser

    with app.app_context():
        user = app.security.datastore.find_user(username=username)
        group = db.session.query(Group).filter_by(name=group_name).first()
        if group is None:
            group = Group()
            group.name = group_name
            group.type = Group.SYSTEM
            db.session.add(group)
            db.session.commit()
        for direction in ("IN", "OUT"):
            db.session.add(GroupUser(user_id=user.id, group_id=group.id, direction=direction, enabled=True))
        db.session.commit()


@pytest.fixture
def kaszub_in_biali(app, user_id):
    _join(app, "kaszub", "biali")
    return user_id


@pytest.fixture
def bob(app):
    return _account(app, "bob", [("biali", "IN", True), ("biali", "OUT", True)], ["bob-uid"])


@pytest.fixture
def carol(app):
    return _account(app, "carol", [("niebiescy", "IN", True), ("niebiescy", "OUT", True)], ["carol-uid"])


def dest(**attrs):
    inner = "".join(f'<dest {k}="{v}"/>' for k, v in attrs.items())
    return f'<__taklab_rtc v="1" kind="invite" session="s1" from="{SENDER_UID}" data="e30="/><marti>{inner}</marti>'


def test_signal_to_shared_group_delivered_once_with_stamp(controller, kaszub_in_biali, bob, sender_eud):
    deliver(controller, make_event(FORGED + dest(uid="bob-uid"), event_type=RTC), kaszub_in_biali)

    [(key, body)] = published(controller, "dms")
    assert key == "bob-uid"
    assert senders(body["cot"]) == ["kaszub"]
    assert published(controller, "groups") == []


def test_signal_to_other_group_dropped(controller, kaszub_in_biali, carol, sender_eud):
    deliver(controller, make_event(dest(uid="carol-uid"), event_type=RTC), kaszub_in_biali)
    assert published(controller, "dms") == []


def test_signal_by_callsign_dropped(controller, kaszub_in_biali, bob, sender_eud):
    deliver(controller, make_event(dest(callsign="BOB-UID"), event_type=RTC), kaszub_in_biali)
    assert published(controller, "dms") == []


def test_signal_without_dest_goes_nowhere(controller, kaszub_in_biali, sender_eud):
    deliver(controller, make_event("", event_type=RTC), kaszub_in_biali)
    assert controller.rabbit_channel.basic_publish.call_args_list == []


def test_signal_without_account_goes_nowhere(controller, bob, sender_eud):
    deliver(controller, make_event(dest(uid="bob-uid"), event_type=RTC), None)
    assert controller.rabbit_channel.basic_publish.call_args_list == []


def test_signal_to_unknown_device_dropped(controller, kaszub_in_biali, sender_eud):
    deliver(controller, make_event(dest(uid="ghost"), event_type=RTC), kaszub_in_biali)
    assert published(controller, "dms") == []


def test_signal_is_not_stored(app, controller, kaszub_in_biali, bob, sender_eud):
    deliver(controller, make_event(dest(uid="bob-uid"), event_type=RTC, event_uid="rtc-1"), kaszub_in_biali)
    assert stored_types(app) == []


def test_signal_from_federation_account_dropped(app, controller, federation_user_id, bob, sender_eud):
    _join(app, "fed_FED_PARTNER", "biali")
    deliver(controller, make_event(dest(uid="bob-uid"), event_type=RTC), federation_user_id)
    assert published(controller, "dms") == []


def test_chat_by_callsign_still_routed_and_stored(app, controller, user_id, sender_eud):
    deliver(controller, make_event(dest(callsign="stacja1")), user_id)

    [(key, body)] = published(controller, "dms")
    assert key == "stacja1"
    assert senders(body["cot"]) == ["kaszub"]
    assert stored_types(app) == ["b-t-f"]


def test_signal_with_someone_elses_from_dropped(controller, kaszub_in_biali, bob, sender_eud):
    forged = '<__taklab_rtc v="1" kind="group-sync" session="g1" from="bob-uid" data="e30="/>'
    deliver(controller, make_event(forged + '<marti><dest uid="bob-uid"/></marti>', event_type=RTC), kaszub_in_biali)
    assert published(controller, "dms") == []


def test_signal_with_two_bodies_dropped(controller, kaszub_in_biali, bob, sender_eud):
    two = dest(uid="bob-uid").replace("<marti>", f'<__taklab_rtc v="1" kind="hangup" session="s2" from="{SENDER_UID}" data="e30="/><marti>')
    deliver(controller, make_event(two, event_type=RTC), kaszub_in_biali)
    assert published(controller, "dms") == []


def body_to(to, marti=""):
    return f'<__taklab_rtc v="1" kind="invite" session="s1" from="{SENDER_UID}" to="{to}" data="e30="/>{marti}'


def test_signal_routed_by_to_when_commo_rewrote_marti(controller, kaszub_in_biali, bob, sender_eud):
    # Commo w ATAK i TAKX zamienia <dest uid> na <dest callsign>; adresat jedzie w to=
    deliver(controller, make_event(body_to("bob-uid", '<marti><dest callsign="BOB"/></marti>'), event_type=RTC), kaszub_in_biali)

    [(key, body)] = published(controller, "dms")
    assert key == "bob-uid"
    assert senders(body["cot"]) == ["kaszub"]


def test_signal_routed_by_to_without_marti(controller, kaszub_in_biali, bob, sender_eud):
    deliver(controller, make_event(body_to("bob-uid"), event_type=RTC), kaszub_in_biali)
    assert [key for key, _ in published(controller, "dms")] == ["bob-uid"]


def test_to_takes_precedence_over_marti(controller, kaszub_in_biali, bob, carol, sender_eud):
    _join_bob_carol_marti = '<marti><dest uid="carol-uid"/></marti>'
    deliver(controller, make_event(body_to("bob-uid", _join_bob_carol_marti), event_type=RTC), kaszub_in_biali)
    assert [key for key, _ in published(controller, "dms")] == ["bob-uid"]


def test_signal_to_other_group_by_to_dropped(controller, kaszub_in_biali, carol, sender_eud):
    deliver(controller, make_event(body_to("carol-uid"), event_type=RTC), kaszub_in_biali)
    assert published(controller, "dms") == []


def test_signal_to_self_by_to_dropped(controller, kaszub_in_biali, sender_eud):
    deliver(controller, make_event(body_to(SENDER_UID), event_type=RTC), kaszub_in_biali)
    assert published(controller, "dms") == []
