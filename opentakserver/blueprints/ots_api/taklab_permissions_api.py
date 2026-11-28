"""taklab: /api/taklab/permissions - grant and revoke single permission roles.

Callers: administrator or role_admin. Validation errors are 400 with
{"success": false, "error": ...}, never 403: CloudTAK treats 401/403 from OTS
as an expired session. Grant/revoke changes exactly one role and never touches
the other roles of the account (and never administrator or user).
"""

import bleach
from flask import Blueprint
from flask import current_app as app
from flask import jsonify
from flask_babel import gettext
from flask_security import current_user, roles_accepted
from sqlalchemy import func

from opentakserver.extensions import db
from opentakserver.models.role import Role
from opentakserver.models.user import User
from opentakserver.taklab_permissions import FORBIDDEN_ROLES, PERMISSION_ROLES

taklab_permissions_api = Blueprint("taklab_permissions_api", __name__)


def _error(message):
    return jsonify({"success": False, "error": message}), 400


def _ldap_error():
    if app.config.get("OTS_ENABLE_LDAP"):
        return _error(gettext("LDAP is enabled, please use your LDAP server to assign roles"))
    return None


def _permissions_of(user):
    names = {r.name for r in user.roles}
    return [name for name in PERMISSION_ROLES if name in names]


def _find_user(username):
    """Exact match first, then a unique case-insensitive one.

    Flask-Security logs users in case-insensitively, so CloudTAK may hold the
    name as typed (jan) for the OTS account Jan. Two accounts differing only by
    case are ambiguous: treat as not found.
    """
    user = User.query.filter_by(username=username).first()
    if user is not None:
        return user
    matches = User.query.filter(func.lower(User.username) == username.lower()).limit(2).all()
    return matches[0] if len(matches) == 1 else None


@taklab_permissions_api.route("/api/taklab/permissions/roles", methods=["GET"])
@roles_accepted("administrator", "role_admin")
def list_permission_roles():
    if (err := _ldap_error()) is not None:
        return err
    results = []
    for name, description in PERMISSION_ROLES.items():
        role = Role.query.filter_by(name=name).first()
        results.append({"name": name, "description": role.description if role else description})
    return jsonify({"success": True, "results": results})


@taklab_permissions_api.route("/api/taklab/permissions/users/<username>", methods=["GET"])
@roles_accepted("administrator", "role_admin")
def account_permissions(username):
    if (err := _ldap_error()) is not None:
        return err
    username = bleach.clean(username)
    user = _find_user(username)
    if user is None:
        return _error(f"Konto {username} nie istnieje")
    return jsonify(
        {
            "success": True,
            "username": user.username,
            "active": bool(user.active),
            "administrator": any(r.name == "administrator" for r in user.roles),
            "roles": sorted(r.name for r in user.roles),
            "permissions": _permissions_of(user),
        }
    )


def _change(username, role_name, grant):
    if (err := _ldap_error()) is not None:
        return err
    username = bleach.clean(username)
    role_name = bleach.clean(role_name)
    if role_name in FORBIDDEN_ROLES:
        return _error(f"Roli {role_name} nie można nadać ani odebrać na karcie uprawnień")
    if role_name not in PERMISSION_ROLES:
        return _error(f"Rola {role_name} nie jest uprawnieniem")
    role = app.security.datastore.find_role(role_name)
    if role is None:
        return _error(f"Rola {role_name} nie istnieje w OTS")
    user = _find_user(username)
    if user is None:
        return _error(f"Konto {username} nie istnieje")
    if (
        not grant
        and role_name == "role_admin"
        and user.username == current_user.username
        and not current_user.has_role("administrator")
    ):
        return _error("Nie możesz odebrać sobie uprawnienia role_admin")

    has_role = any(r.name == role_name for r in user.roles)
    if grant and not has_role:
        app.security.datastore.add_role_to_user(user, role)
    elif not grant and has_role:
        app.security.datastore.remove_role_from_user(user, role)
    db.session.commit()
    return jsonify({"success": True, "permissions": _permissions_of(user)})


@taklab_permissions_api.route(
    "/api/taklab/permissions/users/<username>/roles/<role>", methods=["POST"]
)
@roles_accepted("administrator", "role_admin")
def grant_permission(username, role):
    return _change(username, role, True)


@taklab_permissions_api.route(
    "/api/taklab/permissions/users/<username>/roles/<role>", methods=["DELETE"]
)
@roles_accepted("administrator", "role_admin")
def revoke_permission(username, role):
    return _change(username, role, False)
