"""Logowanie do Mumble kontem OTS, bez Ice (testowalne bez Murmura).

Decyzja taklab z 23 XI 2026 (wtyczka ATAK TakLab): nazwa w Mumble to
"<znak wywoławczy> (<konto>)", hasło to token rejestracji albo hasło konta.
Wspólne hasło środowiska nie trafia do telefonów; przepuszczamy je dalej do
Murmura (-2), który sam sprawdza serverpassword. Tak łączą się połączenia
techniczne w klastrze (rejestr głosu, echo, PTT z CloudTAK). SuperUser także
idzie dalej, bo jego hasło trzyma Murmur.
"""

import re
import threading
import time
import zlib
from typing import Callable

# Konto jak w UsernameValidator OTS: litery i cyfry Unicode, "_" i ".".
_DISPLAY_NAME = re.compile(r"^(?P<callsign>.*\S)\s*\((?P<account>[\w.]+)\)$")

FALL_THROUGH = -2
REJECT = -1


def parse_display_name(name: str) -> tuple[str, str] | None:
    """("Alfa 1 (pluton1)") -> ("Alfa 1", "pluton1"); konto z ostatniego nawiasu."""
    match = _DISPLAY_NAME.match(name or "")
    if not match:
        return None
    return match.group("callsign").strip(), match.group("account")


def session_id(account: str, callsign: str, device: str = "") -> int:
    """Stały identyfikator pary konto+znak, a gdy klient pokazał certyfikat,
    także urządzenia. Ten sam identyfikator = Murmur wyrzuca poprzednie
    połączenie ("Disconnecting ghost"), więc ponowne połączenie telefonu zamyka
    jego własny duch, a dwa urządzenia z tym samym kontem i znakiem już nie
    wyrzucają się nawzajem (kraszczady, 9 XII 2026)."""
    key = f"{account}\0{callsign}" + (f"\0{device}" if device else "")
    return 1_000_000_000 + zlib.crc32(key.encode()) % 1_000_000_000


class DeviceSlots:
    """Numer urządzenia w obrębie pary konto+znak, liczony od 1.

    Murmur wyrzuca poprzednie połączenie także przy tej samej nazwie, więc
    drugie urządzenie musi dostać inną nazwę: "<znak>-2 (<konto>)". Numer jest
    stały dla urządzenia, póki łączy się częściej niż co ttl_s; potem miejsce
    się zwalnia. Stan tylko w pamięci: po restarcie OTS numery liczą się od
    nowa w kolejności łączenia.

    Urządzenie = skrót certyfikatu klienta TLS. Murmur liczy go z uzgodnienia,
    więc klient musi mieć klucz; certyfikat nie służy do uwierzytelnienia
    (to dalej token albo hasło konta), tylko do rozróżnienia urządzeń.
    """

    def __init__(self, ttl_s: float = 24 * 3600):
        self._ttl_s = ttl_s
        self._lock = threading.Lock()
        self._slots: dict[tuple[str, str], dict[str, tuple[int, float]]] = {}

    def assign(self, account: str, callsign: str, device: str, now: float | None = None) -> int:
        now = time.monotonic() if now is None else now
        with self._lock:
            devices = self._slots.setdefault((account, callsign.lower()), {})
            for key, (_, seen) in list(devices.items()):
                if now - seen > self._ttl_s:
                    del devices[key]
            if device in devices:
                number = devices[device][0]
            else:
                taken = {n for n, _ in devices.values()}
                number = next(n for n in range(1, len(taken) + 2) if n not in taken)
            devices[device] = (number, now)
            return number


def device_name(callsign: str, account: str, number: int) -> str:
    return f"{callsign} ({account})" if number == 1 else f"{callsign}-{number} ({account})"


def decide(
    name: str,
    password: str,
    find_user: Callable[[str], object],
    token_belongs_to: Callable[[str, str], bool],
    verify_password: Callable[[str, str], bool],
    shared_password: str,
    certhash: str = "",
    slots: DeviceSlots | None = None,
    now: float | None = None,
) -> tuple[int, str | None]:
    """(identyfikator, nowa nazwa) dla Murmura: >=0 wpuść, -1 odrzuć, -2 dalej."""
    if name == "SuperUser":
        return FALL_THROUGH, None
    if shared_password and password == shared_password:
        return FALL_THROUGH, None

    parsed = parse_display_name(name)
    if parsed is None:
        return REJECT, None
    callsign, account = parsed

    user = find_user(account)
    if user is None or not getattr(user, "active", False):
        return REJECT, None

    if token_belongs_to(password, account) or (
        password and verify_password(password, getattr(user, "password", None))
    ):
        if certhash and slots is not None:
            number = slots.assign(account, callsign, certhash, now)
            return session_id(account, callsign, certhash), device_name(callsign, account, number)
        return session_id(account, callsign), name
    return REJECT, None
