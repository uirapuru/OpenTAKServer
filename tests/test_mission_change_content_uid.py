"""Zmiana misji dla obiektu CoT podaje jego UID w polu contentUid.

TAK Server wpisuje UID obiektu do `contentUid` także dla zmian obiektów, nie tylko
plików. OTS brał to pole wyłącznie z kolumny `content_uid` (pliki), więc dla
obiektów oddawał `null`. TAKX szukał obiektu po pustym UID, rzucał
NullPointerException i nie pokazywał misji w Data Sync (kraszczady, 8 XII 2026).
"""

from opentakserver.extensions import db
from tests.test_mission_package_upload import (  # noqa: F401  (fixtures)
    CLIENT_UID,
    GUID,
    MISSION,
    auth_headers,
    cert_user,
    channel,
    mission_app,
    server_key,
)


def test_uid_change_reports_object_uid_as_content_uid(mission_app, channel, server_key):
    client = mission_app.test_client()
    added = client.put(
        f"/Marti/api/missions/guid/{GUID}/contents?creatorUid={CLIENT_UID}",
        json={"uids": ["point-1"]},
        headers=auth_headers(server_key),
    )
    assert added.status_code == 200, added.get_data(as_text=True)

    response = client.get(
        f"/Marti/api/missions/{MISSION}/changes", headers=auth_headers(server_key)
    )

    assert response.status_code == 200, response.get_data(as_text=True)
    uid_changes = [c for c in response.get_json()["data"] if "details" in c]
    assert [c["contentUid"] for c in uid_changes] == ["point-1"]


def test_file_change_keeps_file_uid_as_content_uid(mission_app):
    from opentakserver.models.MissionChange import MissionChange

    change = MissionChange()
    change.content_uid = "file-uid-1"
    change.mission_uid = None
    assert change.to_json()["contentUid"] == "file-uid-1"


def add_group(app, name="__ANON__"):
    from opentakserver.models.Group import Group
    from opentakserver.models.GroupMission import GroupMission

    with app.app_context():
        group = db.session.query(Group).filter_by(name=name).first()
        if group is None:
            group = Group()
            group.name = name
            group.type = Group.SYSTEM
            db.session.add(group)
            db.session.flush()
        link = GroupMission()
        link.mission_name = MISSION
        link.group_id = group.id
        db.session.add(link)
        db.session.commit()


def test_single_mission_lists_group_names_like_tak_server(mission_app, server_key):
    """TAK Server i node-tak (CloudTAK) mają groups jako listę nazw. TAKX odrzucał
    całą misję ("Failed downloading feed"), gdy OTS oddawał obiekty {id, name}."""
    add_group(mission_app)

    response = mission_app.test_client().get(
        f"/Marti/api/missions/{MISSION}?changes=true&logs=true",
        headers=auth_headers(server_key),
    )

    assert response.status_code == 200, response.get_data(as_text=True)
    assert response.get_json()["data"][0]["groups"] == ["__ANON__"]
