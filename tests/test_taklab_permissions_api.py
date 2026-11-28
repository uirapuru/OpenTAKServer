import pytest
from flask_security import hash_password

from opentakserver.extensions import db
from opentakserver.taklab_permissions import PERMISSION_ROLES, seed_permission_roles


@pytest.fixture
def seeded(app):
    with app.app_context():
        app.security.datastore.find_or_create_role(name="user")
        app.security.datastore.find_or_create_role(
            name="administrator", permissions={"administrator"}
        )
        seed_permission_roles(app.security.datastore)


def make_user(app, username, roles, password="Haslo123!"):
    with app.app_context():
        for name in roles:
            app.security.datastore.find_or_create_role(name=name)
        app.security.datastore.create_user(
            username=username, password=hash_password(password), roles=list(roles)
        )
        db.session.commit()


def login(client, username, password):
    response = client.post(
        "/api/login?include_auth_token", json={"username": username, "password": password}
    )
    return {"Authentication-Token": response.json["response"]["user"]["authentication_token"]}


def test_roles_list_names_and_polish_descriptions(auth, seeded):
    r = auth.get("/api/taklab/permissions/roles")
    assert r.status_code == 200
    assert [x["name"] for x in r.json["results"]] == list(PERMISSION_ROLES)
    assert r.json["results"][0]["description"] == PERMISSION_ROLES["camera_control"]


def test_plain_user_and_anonymous_refused(app, client, seeded):
    make_user(app, "jan", ["user"])
    h = login(client, "jan", "Haslo123!")
    assert client.get("/api/taklab/permissions/roles", headers=h).status_code == 403
    assert client.get("/api/taklab/permissions/roles").status_code in (401, 403)


def test_account_permissions_lists_only_permission_roles(app, auth, seeded):
    make_user(app, "jan", ["user", "recordings"])
    body = auth.get("/api/taklab/permissions/users/jan").json
    assert body["permissions"] == ["recordings"] and body["roles"] == ["recordings", "user"]
    assert body["administrator"] is False and body["active"] is True
    assert body["username"] == "jan"


def test_unknown_account_400(auth, seeded):
    r = auth.get("/api/taklab/permissions/users/nikt")
    assert r.status_code == 400 and r.json == {"success": False, "error": "Konto nikt nie istnieje"}


def test_account_found_case_insensitively(app, auth, seeded):
    make_user(app, "Jan", ["user", "recordings"])
    body = auth.get("/api/taklab/permissions/users/jan").json
    assert body["success"] is True and body["username"] == "Jan"
    r = auth.post("/api/taklab/permissions/users/JAN/roles/camera_control")
    assert r.status_code == 200 and r.json["permissions"] == ["camera_control", "recordings"]
    r = auth.delete("/api/taklab/permissions/users/jAn/roles/recordings")
    assert r.status_code == 200 and r.json["permissions"] == ["camera_control"]


def test_exact_match_wins_and_ambiguous_case_is_unknown(app, auth, seeded):
    make_user(app, "Jan", ["user", "recordings"])
    make_user(app, "JAN", ["user"])
    assert auth.get("/api/taklab/permissions/users/Jan").json["permissions"] == ["recordings"]
    assert auth.get("/api/taklab/permissions/users/JAN").json["permissions"] == []
    r = auth.get("/api/taklab/permissions/users/jan")
    assert r.status_code == 400 and r.json["error"] == "Konto jan nie istnieje"


def test_role_admin_cannot_revoke_own_role_admin_case_insensitive(app, client, seeded):
    make_user(app, "Ola", ["user", "role_admin"])
    h = login(client, "ola", "Haslo123!")
    r = client.delete("/api/taklab/permissions/users/ola/roles/role_admin", headers=h)
    assert r.status_code == 400


def test_grant_keeps_existing_roles(app, auth, seeded):
    make_user(app, "jan", ["user", "administrator", "recordings"])
    r = auth.post("/api/taklab/permissions/users/jan/roles/camera_control")
    assert r.status_code == 200 and r.json["permissions"] == ["camera_control", "recordings"]
    assert set(auth.get("/api/taklab/permissions/users/jan").json["roles"]) == {
        "user", "administrator", "recordings", "camera_control"}


def test_grant_and_revoke_are_idempotent(app, auth, seeded):
    make_user(app, "jan", ["user"])
    for _ in range(2):
        r = auth.post("/api/taklab/permissions/users/jan/roles/recordings")
        assert r.status_code == 200 and r.json["permissions"] == ["recordings"]
    assert auth.get("/api/taklab/permissions/users/jan").json["roles"] == ["recordings", "user"]
    for _ in range(2):
        r = auth.delete("/api/taklab/permissions/users/jan/roles/recordings")
        assert r.status_code == 200 and r.json["permissions"] == []
    assert auth.delete("/api/taklab/permissions/users/jan/roles/bot_chat").status_code == 200


def test_revoke_only_removes_that_role(app, auth, seeded):
    make_user(app, "jan", ["user", "camera_control", "recordings"])
    auth.delete("/api/taklab/permissions/users/jan/roles/camera_control")
    assert set(auth.get("/api/taklab/permissions/users/jan").json["roles"]) == {"user", "recordings"}


@pytest.mark.parametrize("role", ["administrator", "user"])
@pytest.mark.parametrize("method", ["post", "delete"])
def test_forbidden_roles_rejected_and_roles_unchanged(app, auth, seeded, role, method):
    make_user(app, "jan", ["user"])
    r = getattr(auth, method)(f"/api/taklab/permissions/users/jan/roles/{role}")
    assert r.status_code == 400 and r.json["success"] is False
    assert auth.get("/api/taklab/permissions/users/jan").json["roles"] == ["user"]


def test_unknown_role_rejected_even_if_it_exists_in_db(app, auth, seeded):
    with app.app_context():
        app.security.datastore.find_or_create_role(name="custom")
        db.session.commit()
    make_user(app, "jan", ["user"])
    for role in ("custom", "superuser"):
        r = auth.post(f"/api/taklab/permissions/users/jan/roles/{role}")
        assert r.status_code == 400 and r.json["error"] == f"Rola {role} nie jest uprawnieniem"


def test_permission_role_missing_in_db_400(app, auth, seeded):
    with app.app_context():
        role = app.security.datastore.find_role("recordings")
        db.session.delete(role)
        db.session.commit()
    make_user(app, "jan", ["user"])
    r = auth.post("/api/taklab/permissions/users/jan/roles/recordings")
    assert r.status_code == 400 and r.json["error"] == "Rola recordings nie istnieje w OTS"


def test_role_admin_session_cannot_grant_administrator(app, client, seeded):
    make_user(app, "ra", ["user", "role_admin"])
    make_user(app, "jan", ["user"])
    h = login(client, "ra", "Haslo123!")
    assert client.post("/api/taklab/permissions/users/jan/roles/camera_control", headers=h).status_code == 200
    assert client.post("/api/taklab/permissions/users/jan/roles/administrator", headers=h).status_code == 400
    assert client.post("/api/taklab/permissions/users/ra/roles/administrator", headers=h).status_code == 400


def test_role_admin_cannot_revoke_own_role_admin(app, client, seeded):
    make_user(app, "ra", ["user", "role_admin"])
    h = login(client, "ra", "Haslo123!")
    r = client.delete("/api/taklab/permissions/users/ra/roles/role_admin", headers=h)
    assert r.status_code == 400 and r.json["error"] == "Nie możesz odebrać sobie uprawnienia role_admin"


def test_administrator_may_revoke_own_role_admin(app, client, seeded):
    make_user(app, "adm", ["user", "administrator", "role_admin"])
    h = login(client, "adm", "Haslo123!")
    r = client.delete("/api/taklab/permissions/users/adm/roles/role_admin", headers=h)
    assert r.status_code == 200


def test_ldap_every_route_400(app, auth, seeded):
    app.config["OTS_ENABLE_LDAP"] = True
    for method, path in [("get", "/api/taklab/permissions/roles"),
                         ("get", "/api/taklab/permissions/users/x"),
                         ("post", "/api/taklab/permissions/users/x/roles/camera_control"),
                         ("delete", "/api/taklab/permissions/users/x/roles/camera_control")]:
        r = getattr(auth, method)(path)
        assert r.status_code == 400
        assert r.json == {
            "success": False,
            "error": "LDAP is enabled, please use your LDAP server to assign roles",
        }
