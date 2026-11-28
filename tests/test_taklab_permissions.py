from opentakserver.models.role import Role
from opentakserver.taklab_permissions import (
    FORBIDDEN_ROLES,
    MANAGER_ROLES,
    PERMISSION_ROLES,
    seed_permission_roles,
)

EXPECTED = ["camera_control", "video_analysis", "gpu_control", "bot_chat", "bot_control",
            "stream_publish", "recordings", "voice_listen_all", "mission_report", "role_admin"]


def test_permission_roles_exact_names():
    assert list(PERMISSION_ROLES) == EXPECTED
    assert all(PERMISSION_ROLES[n] for n in EXPECTED)
    assert FORBIDDEN_ROLES == frozenset({"administrator", "user"})
    assert MANAGER_ROLES == frozenset({"administrator", "role_admin"})


def test_seed_creates_each_role_with_single_permission_of_same_name(app):
    with app.app_context():
        seed_permission_roles(app.security.datastore)
        for name in EXPECTED:
            role = app.security.datastore.find_role(name)
            assert role.get_permissions() == {name}
            assert role.description == PERMISSION_ROLES[name]


def test_seed_is_idempotent_and_repairs_existing_role(app):
    with app.app_context():
        app.security.datastore.find_or_create_role(name="camera_control", description="stare", permissions={"x"})
        seed_permission_roles(app.security.datastore)
        seed_permission_roles(app.security.datastore)
        role = app.security.datastore.find_role("camera_control")
        assert role.description == PERMISSION_ROLES["camera_control"]
        assert role.get_permissions() == {"camera_control"}
        assert Role.query.filter_by(name="camera_control").count() == 1


def test_seed_leaves_user_and_administrator_alone(app):
    with app.app_context():
        app.security.datastore.find_or_create_role(name="administrator", permissions={"administrator"})
        seed_permission_roles(app.security.datastore)
        assert app.security.datastore.find_role("administrator").get_permissions() == {"administrator"}


def test_main_seeds_permission_roles():
    import inspect

    import opentakserver.app as app_module

    assert "seed_permission_roles(" in inspect.getsource(app_module.main)
