"""EudHandler.handle_cot(): tożsamość połączenia ustala tylko komunikat położenia (typ a-*).

Wtyczka TakLab wysyła znacznik kamery stacji (<uid>-taklab-video, typ b-m-p-s-p-loc,
z <contact>) tym samym połączeniem co ATAK. Gdy po ponownym połączeniu znacznik
wyprzedził położenie telefonu, OTS przypisywał połączeniu uid kamery: kolejka
telefonu zostawała bez odbiorcy i polecenia kamery oraz wiadomości bezpośrednie
do telefonu przepadały (29 XI 2026, public).
"""

import contextlib
import logging
from types import SimpleNamespace

import pytest

from opentakserver.eud_handler import EudHandler as eud_module
from opentakserver.eud_handler.EudHandler import EudHandler

PHONE = "ANDROID-cc80be0f959318f9"

CAMERA_MARKER = (
    f'<event version="2.0" uid="{PHONE}-taklab-video" type="b-m-p-s-p-loc" how="m-g">'
    '<point lat="52.0" lon="21.0" hae="0" ce="10" le="10"/>'
    '<detail><contact callsign="operator – wideo"/></detail></event>'
)

PHONE_SA = (
    f'<event version="2.0" uid="{PHONE}" type="a-f-G-U-C" how="m-g">'
    '<point lat="52.0" lon="21.0" hae="0" ce="10" le="10"/>'
    '<detail><contact callsign="operator" endpoint="*:-1:stcp"/>'
    '<takv device="XCover5" platform="ATAK-CIV" os="34" version="5.8.0"/></detail></event>'
)


@pytest.fixture(autouse=True)
def no_database(monkeypatch):
    noop = lambda: None
    monkeypatch.setattr(
        eud_module, "db", SimpleNamespace(session=SimpleNamespace(close=noop), engine=SimpleNamespace(dispose=noop))
    )


def make_handler():
    handler = EudHandler.__new__(EudHandler)
    handler.app = SimpleNamespace(app_context=contextlib.nullcontext)
    handler.logger = logging.getLogger("test")
    handler.is_ssl = False
    handler.is_authenticated = True
    handler.uid = None
    handler.shared_invite_checked = True
    handler.pong = lambda event: False
    handler.publish_cot = lambda event: None
    identified = []

    def parse_device_info(event):
        identified.append(event.attrs.get("uid"))
        handler.uid = event.attrs.get("uid")

    handler.parse_device_info = parse_device_info
    return handler, identified


def test_marker_before_sa_does_not_identify_the_connection():
    handler, identified = make_handler()

    handler.handle_cot(CAMERA_MARKER)
    handler.handle_cot(PHONE_SA)

    assert identified == [PHONE]
    assert handler.uid == PHONE


def test_sa_first_identifies_as_before():
    handler, identified = make_handler()

    handler.handle_cot(PHONE_SA)
    handler.handle_cot(CAMERA_MARKER)

    assert identified == [PHONE]
