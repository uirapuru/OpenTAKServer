"""EudHandler.publish_cot(): sygnalizacja rozmów bezpośrednich idzie tylko do cot_parser.

Sygnalizacja (t-x-taklab-rtc*) niesie adresy uczestników rozmowy. Nie trafia
na wymianę firehose (wtyczki i usługi czytające wszystko) ani do federacji.
Obiekt powstaje bez __init__ i bez bazy, jak w test_sender_stamp_handler.py.
"""

import logging
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from bs4 import BeautifulSoup

from opentakserver.eud_handler.EudHandler import EudHandler


def _event(event_type, detail=""):
    xml = (
        f'<event version="2.0" type="{event_type}" uid="e-1" how="h-g-i-g-o">'
        '<point lat="0" lon="0" hae="0" ce="9999999" le="9999999"/>'
        f"<detail>{detail}</detail></event>"
    )
    return BeautifulSoup(xml, "xml").find("event")


@pytest.fixture
def handler():
    h = EudHandler.__new__(EudHandler)
    h.logger = logging.getLogger("test")
    h.app = SimpleNamespace(config={"OTS_RABBITMQ_TTL": "86400000"})
    h.uid = "ANDROID-x"
    h.user = SimpleNamespace(username="alfa", id=1)
    h.rabbit_channel = MagicMock()
    h.rabbit_channel.is_open = True
    h.cached_messages = []
    return h


def exchanges(handler):
    return [c.kwargs["exchange"] for c in handler.rabbit_channel.basic_publish.call_args_list]


def test_rtc_signal_goes_only_to_cot_parser(handler):
    handler.publish_cot(_event("t-x-taklab-rtc-invite", '<marti><dest uid="bob-uid"/></marti>'))
    assert exchanges(handler) == ["cot_parser"]


def test_other_cot_still_goes_to_firehose_and_federation(handler):
    handler.publish_cot(_event("a-f-G-U-C"))
    assert exchanges(handler) == ["firehose", "federation", "cot_parser"]
