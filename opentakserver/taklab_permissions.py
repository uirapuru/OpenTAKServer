"""Taklab permission roles: each role carries one Flask-Security permission of the same name."""

PERMISSION_ROLES = {
    "camera_control": "Sterowanie kamerą stacji (obrót, przybliżenie)",
    "video_analysis": "Analiza wideo",
    "gpu_control": "Włączanie i wyłączanie serwera obliczeń GPU",
    "bot_chat": "Rozmowa z botem AI",
    "bot_control": "Sterowanie botem AI (polecenia i ustawienia)",
    "stream_publish": "Nadawanie strumieni wideo",
    "recordings": "Dostęp do nagrań",
    "voice_listen_all": "Słuchanie wszystkich kanałów głosowych",
    "mission_report": "Raport misji",
    "role_admin": "Zarządzanie uprawnieniami kont (bez roli administratora)",
}

# Roles that the grant/revoke routes must never touch.
FORBIDDEN_ROLES = frozenset({"administrator", "user"})

# Roles allowed to manage permission roles of other accounts.
MANAGER_ROLES = frozenset({"administrator", "role_admin"})


def seed_permission_roles(datastore):
    """Create missing permission roles; reset description and permissions of existing ones."""
    from opentakserver.extensions import db

    for name, description in PERMISSION_ROLES.items():
        role = datastore.find_role(name)
        if role is None:
            datastore.find_or_create_role(name=name, description=description, permissions={name})
            continue
        role.description = description
        stale = set(role.get_permissions()) - {name}
        if stale:
            datastore.remove_permissions_from_role(role, stale)
        datastore.add_permissions_to_role(role, {name})
        db.session.add(role)
    db.session.commit()


def account_permissions(user) -> list[str]:
    """Uprawnienia konta: role z PERMISSION_ROLES oraz administrator, posortowane.

    Brak konta albo konto nieaktywne nie ma żadnych uprawnień.
    """
    if user is None or not user.active:
        return []
    names = {role.name for role in user.roles}
    return sorted((names & PERMISSION_ROLES.keys()) | (names & {"administrator"}))
