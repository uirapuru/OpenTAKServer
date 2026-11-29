"""cot_parser podpisuje nadawcę czatu przy rozsyłaniu, na każdej drodze.

Do cot_parser trafiają nie tylko połączenia ATAK (EudHandler), ale też np.
zdarzenia z paczki misji (PUT .../contents/missionpackage), które EudHandler
omijają. Podpis klienta znika przed zapisem do bazy, a serwerowy powstaje
dopiero w route_cot. Zapisane i odtwarzane z misji zdarzenia nie mają więc
podpisu i nie da się ich użyć ponownie jako podpisanego polecenia.
"""

import pytest
from bs4 import BeautifulSoup

from tests.test_cot_parser_origin import (  # noqa: F401 (fikstury)
    controller,
    deliver,
    make_event,
    parse,
    published,
    SENDER_UID,
    sender_eud,
    user_id,
)

FORGED = '<__taklab_sender username="admin"/>'


def senders(cot):
    return [t["username"] for t in BeautifulSoup(cot, "xml").find_all("__taklab_sender")]


def test_forged_sender_on_dm_replaced_by_account_of_publisher(controller, user_id, sender_eud):
    deliver(controller, make_event(FORGED + '<marti><dest callsign="stacja1"/></marti>'), user_id)

    [(routing_key, body)] = published(controller, "dms")
    assert routing_key == "stacja1"
    assert senders(body["cot"]) == ["kaszub"]


def test_forged_sender_on_broadcast_chat_removed_without_stamp(controller, user_id, sender_eud):
    # Stacja przyjmuje tylko wiadomości bezpośrednie; rozgłoszenie idzie bez podpisu
    deliver(controller, make_event(FORGED + "<__chat/>"), user_id)

    bodies = published(controller, "groups")
    assert bodies
    for _, body in bodies:
        assert senders(body["cot"]) == []


def test_chat_without_account_goes_out_unsigned(controller, sender_eud):
    deliver(controller, make_event(FORGED + '<marti><dest callsign="stacja1"/></marti>'), None)

    [(_, body)] = published(controller, "dms")
    assert senders(body["cot"]) == []


def test_stored_chat_has_no_sender_stamp(app, controller, user_id, sender_eud):
    from opentakserver.extensions import db
    from opentakserver.models.CoT import CoT

    deliver(controller, make_event(FORGED + '<marti><dest callsign="stacja1"/></marti>'), user_id)

    with app.app_context():
        [stored] = db.session.execute(db.select(CoT)).scalars()
        assert senders(stored.xml) == []


def test_route_cot_called_directly_stamps(controller, user_id):
    event = parse(make_event(FORGED + '<marti><dest uid="station-uid"/></marti>'))

    controller.route_cot(event, SENDER_UID, user_id)

    [(_, body)] = published(controller, "dms")
    assert senders(body["cot"]) == ["kaszub"]


COMMAND_DETAIL = (
    FORGED.replace('"admin"/>', '"admin" permissions="administrator"/>')
    + '<__taklab_camera_command id="c1" action="pan"/>'
)
COMMAND_TYPE = "t-x-taklab-camera"


def stamps(cot):
    return [t.attrs for t in BeautifulSoup(cot, "xml").find_all("__taklab_sender")]


def grant(app, username, role):
    from opentakserver.extensions import db
    from opentakserver.taklab_permissions import seed_permission_roles

    with app.app_context():
        datastore = app.security.datastore
        seed_permission_roles(datastore)
        user = datastore.find_user(username=username)
        if role:
            datastore.add_role_to_user(user, role)
        db.session.commit()


def revoke(app, username, role):
    from opentakserver.extensions import db

    with app.app_context():
        datastore = app.security.datastore
        datastore.remove_role_from_user(datastore.find_user(username=username), role)
        db.session.commit()


def command(extra=""):
    return make_event(COMMAND_DETAIL + extra, event_type=COMMAND_TYPE)


def test_camera_command_dm_stamped_with_current_permissions(app, controller, user_id, sender_eud):
    grant(app, "kaszub", "camera_control")

    deliver(controller, command('<marti><dest uid="ANDROID-abc123"/></marti>'), user_id)

    [(routing_key, body)] = published(controller, "dms")
    assert routing_key == "ANDROID-abc123"
    assert stamps(body["cot"]) == [{"username": "kaszub", "permissions": "camera_control"}]


def test_revoked_permission_applies_to_next_command(app, controller, user_id, sender_eud):
    grant(app, "kaszub", "camera_control")
    dm = command('<marti><dest uid="ANDROID-abc123"/></marti>')

    deliver(controller, dm, user_id)
    revoke(app, "kaszub", "camera_control")
    deliver(controller, dm, user_id)

    [(_, first), (_, second)] = published(controller, "dms")
    assert stamps(first["cot"])[0]["permissions"] == "camera_control"
    assert stamps(second["cot"]) == [{"username": "kaszub", "permissions": ""}]


def test_camera_command_without_account_goes_out_unsigned(controller, sender_eud):
    deliver(controller, command('<marti><dest uid="ANDROID-abc123"/></marti>'), None)

    [(_, body)] = published(controller, "dms")
    assert stamps(body["cot"]) == []


def test_broadcast_camera_command_has_no_stamp(app, controller, user_id, sender_eud):
    grant(app, "kaszub", "camera_control")

    deliver(controller, command(), user_id)

    bodies = published(controller, "groups")
    assert bodies
    for _, body in bodies:
        assert stamps(body["cot"]) == []


@pytest.fixture
def federation_user_id(app):
    from flask_security import hash_password

    from opentakserver.extensions import db

    with app.app_context():
        user = app.security.datastore.create_user(
            username="fed_FED_PARTNER", password=hash_password("secret")
        )
        db.session.commit()
        return user.id


def test_camera_command_from_federation_account_unsigned(app, controller, federation_user_id, sender_eud):
    # Konto techniczne federacji (sidecar) nie podpisuje polecenia kamery,
    # nawet gdy ktoś nada mu camera_control: polecenie z federacji nie ma podpisu
    grant(app, "fed_FED_PARTNER", "camera_control")

    deliver(controller, command('<marti><dest uid="ANDROID-abc123"/></marti>'), federation_user_id)

    [(routing_key, body)] = published(controller, "dms")
    assert routing_key == "ANDROID-abc123"
    assert stamps(body["cot"]) == []
