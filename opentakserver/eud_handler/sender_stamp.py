"""Taklab: serwer podpisuje nadawcę wiadomości czatu i polecenia kamery.

Nadawcę czatu wpisuje klient, więc każde konto mogłoby podać się za inne.
Przed rozesłaniem komunikatu serwer usuwa element SENDER_TAG przysłany przez
klienta (w każdym typie komunikatu) i do czatu (b-t-f) dopisuje konto, które
rozpoznał przy połączeniu. Polecenie kamery (t-x-taklab-camera) dostaje do tego
uprawnienia konta (atrybut permissions, nazwy po przecinku, posortowane),
liczone przy każdym komunikacie. Sygnalizacja rozmów bezpośrednich
(t-x-taklab-rtc*) dostaje samo konto, jak czat. Wywołanie bez permissions (EudHandler,
federacja) tylko czyści. Odbiorca, np. stacja leśna wtyczki TakLab, wierzy
tylko temu elementowi.
"""

from collections.abc import Iterable
from xml.etree.ElementTree import Element

from bs4 import BeautifulSoup
from bs4.element import Tag

from opentakserver.taklab_rtc import is_rtc_signal

SENDER_TAG = "__taklab_sender"
CHAT_TYPE = "b-t-f"
CAMERA_COMMAND_TYPE = "t-x-taklab-camera"


def stamp_sender(event: Tag, username: str | None, permissions: Iterable[str] | None = None) -> None:
    for tag in event.find_all(SENDER_TAG):
        tag.decompose()

    if not username:
        return

    event_type = event.get("type")
    attrs = {"username": username}
    if event_type == CAMERA_COMMAND_TYPE and permissions is not None:
        attrs["permissions"] = ",".join(sorted(permissions))
    elif event_type != CHAT_TYPE and not is_rtc_signal(event_type):
        return

    factory = BeautifulSoup("", "xml")
    detail = event.find("detail")
    if detail is None:
        detail = factory.new_tag("detail")
        event.append(detail)
    detail.append(factory.new_tag(SENDER_TAG, attrs=attrs))


def strip_sender_elements(root: Element) -> None:
    """To samo usuwanie dla drzewa ElementTree (konwerter federacji)."""
    for parent in list(root.iter()):
        for child in list(parent):
            if child.tag == SENDER_TAG:
                parent.remove(child)
