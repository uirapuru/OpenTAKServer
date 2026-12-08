"""Taklab: reguły sygnalizacji rozmów bezpośrednich.

Wtyczka TakLab i CloudTAK zestawiają wideorozmowy i prywatne grupy głosowe
bezpośrednio między urządzeniami (WebRTC). Serwer przekazuje tylko
komunikaty sygnalizacji, czyli CoT o typie zaczynającym się od
RTC_TYPE_PREFIX. Niosą adresy uczestników, więc serwer ich nie zapisuje,
nie wysyła do federacji i doręcza wyłącznie adresatowi z <dest uid>.

Decyzja użytkownika z 8 XII 2026: dzwonić i zapraszać do grupy można tylko
osoby z tej samej grupy OTS. Nadawca pisze do swoich grup IN, adresat czyta
ze swoich grup OUT; konto bez grup jest w __ANON__, jak przy zwykłym
rozsyłaniu w route_cot. Konta federacji (fed_*) są wyłączone.

Poświadczenia TURN mają format coturn use-auth-secret: nazwa użytkownika to
"<wygaśnięcie>:<etykieta środowiska>:<konto>", hasło to base64 z
HMAC-SHA1(sekret, nazwa). Etykieta pozwala liczyć ruch przekaźnika osobno
dla każdego środowiska.
"""

import base64
import hashlib
import hmac

from opentakserver.extensions import db

RTC_TYPE_PREFIX = "t-x-taklab-rtc"
RTC_ELEMENT = "__taklab_rtc"
FEDERATION_USERNAME_PREFIX = "fed_"
ANON_GROUP = "__ANON__"


def is_rtc_signal(event_type: str | None) -> bool:
    return bool(event_type) and event_type.startswith(RTC_TYPE_PREFIX)


def _group_names(user_id: int, direction: str) -> set[str]:
    """Włączone grupy konta w danym kierunku. Konto bez członkostw jest w
    __ANON__. Strona OUT idzie za EudHandler: urządzenie z jakimkolwiek
    członkostwem OUT, także wyłączonym, nie czyta z __ANON__. Strona IN idzie
    za route_cot: konto bez włączonych członkostw IN pisze do __ANON__."""
    from opentakserver.models.Group import Group
    from opentakserver.models.GroupUser import GroupUser

    rows = db.session.execute(
        db.select(Group.name, GroupUser.enabled)
        .join(GroupUser, GroupUser.group_id == Group.id)
        .where(GroupUser.user_id == user_id, GroupUser.direction == direction)
    ).all()
    enabled = {name for name, on in rows if on}
    if enabled:
        return enabled
    if direction == Group.OUT and rows:
        return set()
    return {ANON_GROUP}


def _is_federation(user) -> bool:
    return user is None or (user.username or "").startswith(FEDERATION_USERNAME_PREFIX)


def may_signal(sender_user_id: int | None, dest_uid: str) -> bool:
    # Modele importowane w funkcji: User wymaga zainicjowanej aplikacji
    from opentakserver.models.EUD import EUD
    from opentakserver.models.Group import Group
    from opentakserver.models.user import User

    if not sender_user_id or not dest_uid:
        return False

    sender = db.session.get(User, sender_user_id)
    if _is_federation(sender):
        return False

    device = db.session.execute(db.select(EUD).where(EUD.uid == dest_uid)).scalar_one_or_none()
    if device is None or device.user_id is None:
        return False
    recipient = db.session.get(User, device.user_id)
    if _is_federation(recipient):
        return False

    return bool(_group_names(sender.id, Group.IN) & _group_names(recipient.id, Group.OUT))


def turn_credentials(secret: str, label: str, account: str, now: int, ttl: int) -> tuple[str, str]:
    username = f"{int(now) + int(ttl)}:{label}:{account}"
    digest = hmac.new(secret.encode(), username.encode(), hashlib.sha1).digest()
    return username, base64.b64encode(digest).decode()
