"""Reguły sygnalizacji rozmów bezpośrednich (taklab_rtc).

Wtyczka TakLab i CloudTAK zestawiają wideorozmowy i prywatne grupy głosowe
bezpośrednio między urządzeniami. Serwer przekazuje tylko komunikaty
sygnalizacji (t-x-taklab-rtc*) i tylko między kontami ze wspólnej grupy
(decyzja użytkownika z 8 XII 2026).
"""

import pytest

from opentakserver.taklab_rtc import is_rtc_signal, may_signal, turn_credentials


def _account(app, username, groups=(), devices=()):
    """Konto z członkostwami [(grupa, kierunek, włączone)] i urządzeniami [uid]."""
    from opentakserver.extensions import db
    from opentakserver.models.EUD import EUD
    from opentakserver.models.Group import Group
    from opentakserver.models.GroupUser import GroupUser

    with app.app_context():
        user = app.security.datastore.create_user(username=username, password="x")
        db.session.commit()
        for name, direction, enabled in groups:
            group = db.session.query(Group).filter_by(name=name).first()
            if group is None:
                group = Group()
                group.name = name
                group.type = Group.SYSTEM
                db.session.add(group)
                db.session.commit()
            db.session.add(
                GroupUser(user_id=user.id, group_id=group.id, direction=direction, enabled=enabled)
            )
        for uid in devices:
            db.session.add(EUD(uid=uid, callsign=uid.upper(), user_id=user.id))
        db.session.commit()
        return user.id


def _orphan_device(app, uid):
    from opentakserver.extensions import db
    from opentakserver.models.EUD import EUD

    with app.app_context():
        db.session.add(EUD(uid=uid, callsign=uid.upper()))
        db.session.commit()


@pytest.fixture
def alice(app):
    return _account(app, "alice", [("biali", "IN", True), ("biali", "OUT", True)], ["alice-uid"])


@pytest.fixture
def bob(app):
    return _account(app, "bob", [("biali", "IN", True), ("biali", "OUT", True)], ["bob-uid"])


@pytest.fixture
def carol(app):
    return _account(app, "carol", [("niebiescy", "IN", True), ("niebiescy", "OUT", True)], ["carol-uid"])


@pytest.fixture
def dave(app):
    return _account(app, "dave", [], ["dave-uid"])


@pytest.fixture
def erin(app):
    return _account(app, "erin", [], ["erin-uid"])


@pytest.fixture
def frank_disabled(app):
    return _account(app, "frank", [("biali", "IN", False), ("biali", "OUT", False)], ["frank-uid"])


@pytest.fixture
def fed_partner(app):
    return _account(app, "fed_partner", [("biali", "IN", True), ("biali", "OUT", True)], ["fed-uid"])


def test_is_rtc_signal():
    assert is_rtc_signal("t-x-taklab-rtc-invite")
    assert is_rtc_signal("t-x-taklab-rtc")
    assert not is_rtc_signal("t-x-taklab-camera")
    assert not is_rtc_signal("b-t-f")
    assert not is_rtc_signal(None)


def test_shared_group_allows(app, alice, bob):
    with app.app_context():
        assert may_signal(alice, "bob-uid")


def test_no_shared_group_refuses(app, alice, carol):
    with app.app_context():
        assert not may_signal(alice, "carol-uid")


def test_both_without_groups_allows(app, dave, erin):
    with app.app_context():
        assert may_signal(dave, "erin-uid")


def test_one_without_groups_refuses(app, dave, bob):
    with app.app_context():
        assert not may_signal(dave, "bob-uid")
        assert not may_signal(bob, "dave-uid")


def test_disabled_membership_does_not_count(app, alice, frank_disabled):
    with app.app_context():
        assert not may_signal(alice, "frank-uid")


def test_unknown_device_refuses(app, alice):
    with app.app_context():
        assert not may_signal(alice, "nobody-uid")


def test_device_without_account_refuses(app, alice):
    _orphan_device(app, "orphan-uid")
    with app.app_context():
        assert not may_signal(alice, "orphan-uid")


def test_federation_sender_refuses(app, fed_partner, bob):
    with app.app_context():
        assert not may_signal(fed_partner, "bob-uid")


def test_federation_recipient_refuses(app, alice, fed_partner):
    with app.app_context():
        assert not may_signal(alice, "fed-uid")


def test_no_sender_refuses(app, bob):
    with app.app_context():
        assert not may_signal(None, "bob-uid")


def test_turn_credentials_vector():
    assert turn_credentials("s3cret", "public", "alice", now=1765200000, ttl=43200) == (
        "1765243200:public:alice",
        "t6o5KXunAG0QOMl8tksD/rrA5sM=",
    )


def test_recipient_with_only_disabled_groups_is_not_anon(app, dave, frank_disabled):
    # OTS nie wiąże z __ANON__ urządzenia, które ma jakiekolwiek członkostwo OUT,
    # także wyłączone (EudHandler), więc konto bez grup też do niego nie zadzwoni
    with app.app_context():
        assert not may_signal(dave, "frank-uid")
