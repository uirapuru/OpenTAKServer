"""Federacja nie przenosi sygnalizacji rozmów bezpośrednich w żadną stronę.

Przychodzące zdarzenia wbudowanej federacji (fed_daemon) idą prosto do grup i na
firehose, z pominięciem cot_parser. fed_daemon pomija zdarzenie, dla którego
konwerter oddaje None, więc filtr typu stoi w konwerterze.
"""

from tests.test_sender_stamp_federation import FakeFederatedEvent, converter  # noqa: F401

RTC_EVENT = (
    '<event version="2.0" uid="x-1" type="t-x-taklab-rtc-invite" how="h-g-i-g-o" '
    'time="2026-12-08T10:00:00Z" start="2026-12-08T10:00:00Z" stale="2026-12-08T10:05:00Z">'
    '<point lat="0" lon="0" hae="0" ce="9999999" le="9999999"/>'
    '<detail><marti><dest uid="bob-uid"/></marti></detail></event>'
)


def _inbound(event_type):
    federated = FakeFederatedEvent()
    federated.event.type = event_type
    federated.event.uid = "x-1"
    federated.event.coordSource = "h-g-i-g-o"
    federated.event.startTime = 1_800_000_000_000
    federated.event.staleTime = 1_800_000_300_000
    federated.event.other = "<detail/>"
    return federated


def test_inbound_rtc_signal_dropped(converter):
    assert converter.federated_event2cot(_inbound("t-x-taklab-rtc-invite")) is None


def test_inbound_other_event_converted(converter):
    assert converter.federated_event2cot(_inbound("a-f-G-U-C"))


def test_outbound_rtc_signal_dropped(converter):
    assert converter.cot2federated_event(RTC_EVENT, "node-1") is None
