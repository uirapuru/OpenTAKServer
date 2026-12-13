"""/Marti/api/taklab/voice/recordings: historia głosówek dla wtyczki TakLab.

OTS sprawdza konto z certyfikatu i zasadę dostępu, po czym przekazuje
wywołanie rejestrowi głosu środowiska (x-voice-token, x-voice-user).
"""

import importlib
import json
from unittest.mock import MagicMock

import pytest
import requests

MODULE = "opentakserver.blueprints.marti_api.taklab_voice_marti_api"
TOKEN = "tok-voice"
LIST = "/Marti/api/taklab/voice/recordings"
AUDIO = LIST + "/7/audio"

ROW = {
    "id": 7, "channel": "Pluton 1", "author": "alice", "source": "mumble",
    "started_at": 1781000000.5, "duration_s": 4.2, "audio_file": "a/7.ogg",
    "transcript": "Zgłaszam kontakt", "transcript_status": "done", "account": "alice",
}
ALLOWED = {"id", "channel", "author", "started_at", "duration_s", "transcript", "transcript_status"}


@pytest.fixture(autouse=True)
def voice_env(monkeypatch):
    monkeypatch.setenv("OTS_TAKLAB_VOICE_URL", "http://e-voice:8080/")
    monkeypatch.setenv("OTS_TAKLAB_VOICE_TOKEN", TOKEN)
    monkeypatch.delenv("OTS_TAKLAB_VOICE_HISTORY_USERS", raising=False)
    monkeypatch.delenv("OTS_TAKLAB_VOICE_HISTORY_BLOCKED", raising=False)
    monkeypatch.setenv("OTS_TAKLAB_VOICE_HISTORY_USERS", "*")


@pytest.fixture
def cert_user(monkeypatch):
    module = importlib.import_module(MODULE)
    current = {"username": "alice"}

    def fake_cert():
        if current["username"] is None:
            return None
        cert = MagicMock()
        cert.subject.get_attributes_for_oid.return_value = [MagicMock(value=current["username"])]
        return cert

    monkeypatch.setattr(module, "verify_client_cert", fake_cert)
    return current


class Upstream:
    def __init__(self):
        self.calls = []
        self.status = 200
        self.body = {"items": [ROW]}
        self.content = None
        self.headers = {}
        self.raise_error = None

    def __call__(self, method, url, timeout=None, **kwargs):
        self.calls.append({"method": method, "url": url, "timeout": timeout, **kwargs})
        if self.raise_error:
            raise self.raise_error
        res = MagicMock()
        res.status_code = self.status
        res.headers = self.headers
        raw = self.content if self.content is not None else json.dumps(self.body).encode()
        res.iter_content.return_value = [raw[i:i + 3] for i in range(0, len(raw), 3)]
        if self.content is not None:
            res.json.side_effect = ValueError("not json")
        else:
            res.json.return_value = self.body
        return res


@pytest.fixture
def upstream(monkeypatch):
    fake = Upstream()
    monkeypatch.setattr(importlib.import_module(MODULE).requests, "request", fake)
    return fake


@pytest.fixture
def alice(app):
    from opentakserver.extensions import db

    with app.app_context():
        app.security.datastore.create_user(username="alice", password="x", active=True)
        db.session.commit()


def test_list_forwards_channel_before_id_and_limit(client, cert_user, upstream, alice):
    res = client.get(LIST, query_string={"channel": "Pluton 1", "before_id": "120", "limit": "20"})
    assert res.status_code == 200, res.text
    assert res.headers["Cache-Control"] == "no-store"
    call = upstream.calls[0]
    assert call["url"] == "http://e-voice:8080/api/v1/recordings"
    assert call["params"] == {"channel": "Pluton 1", "before_id": 120, "limit": 20}
    assert call["headers"] == {"x-voice-token": TOKEN, "x-voice-user": "alice"}
    assert call["timeout"] == (5, 25)
    items = res.json["items"]
    assert len(items) == 1 and set(items[0]) == ALLOWED
    assert items[0]["started_at"] == 1781000000.5 and items[0]["transcript"] == "Zgłaszam kontakt"


def test_limit_is_clamped(client, cert_user, upstream, alice):
    for given, sent in (("5000", 200), ("0", 1), (None, 50)):
        qs = {"channel": "Dowodzenie"}
        if given is not None:
            qs["limit"] = given
        assert client.get(LIST, query_string=qs).status_code == 200
        assert upstream.calls[-1]["params"]["limit"] == sent
    assert "before_id" not in upstream.calls[-1]["params"]


def test_missing_channel_is_400(client, cert_user, upstream, alice):
    res = client.get(LIST)
    assert res.status_code == 400 and res.json["error"] == "Nieprawidłowe zapytanie."
    assert upstream.calls == []


@pytest.mark.parametrize("qs", [{"before_id": "abc"}, {"before_id": "-3"}, {"limit": "x"}])
def test_bad_before_id_is_400(client, cert_user, upstream, alice, qs):
    res = client.get(LIST, query_string={"channel": "Echo", **qs})
    assert res.status_code == 400 and res.json["error"] == "Nieprawidłowe zapytanie."
    assert upstream.calls == []


def test_no_cert_is_403(client, cert_user, upstream, alice):
    cert_user["username"] = None
    for url in (LIST + "?channel=Echo", AUDIO):
        res = client.get(url)
        assert res.status_code == 403 and res.json["error"] == "Wymagany certyfikat klienta."
    assert upstream.calls == []


def test_inactive_account_is_403(app, client, cert_user, upstream):
    from opentakserver.extensions import db

    with app.app_context():
        app.security.datastore.create_user(username="alice", password="x", active=False)
        db.session.commit()
    res = client.get(LIST + "?channel=Echo")
    assert res.status_code == 403 and res.json["error"] == "Konto nie istnieje albo jest wyłączone."
    assert client.get(AUDIO).status_code == 403
    assert upstream.calls == []


def test_blocked_account_is_403_even_with_star(client, cert_user, upstream, alice, monkeypatch):
    monkeypatch.setenv("OTS_TAKLAB_VOICE_HISTORY_USERS", "*")
    monkeypatch.setenv("OTS_TAKLAB_VOICE_HISTORY_BLOCKED", " Alice ")
    for url in (LIST + "?channel=Echo", AUDIO):
        res = client.get(url)
        assert res.status_code == 403
        assert res.json["error"] == "Historia głosu jest wyłączona dla tego konta."
    assert upstream.calls == []


def test_not_listed_account_is_403(client, cert_user, upstream, alice, monkeypatch):
    monkeypatch.setenv("OTS_TAKLAB_VOICE_HISTORY_USERS", "bob")
    assert client.get(LIST + "?channel=Echo").status_code == 403
    monkeypatch.setenv("OTS_TAKLAB_VOICE_HISTORY_USERS", "Bob, ALICE")
    assert client.get(LIST + "?channel=Echo").status_code == 200


def test_empty_allow_list_means_nobody(client, cert_user, upstream, alice, monkeypatch):
    monkeypatch.setenv("OTS_TAKLAB_VOICE_HISTORY_USERS", "")
    assert client.get(LIST + "?channel=Echo").status_code == 403


def test_registry_off_is_404(client, cert_user, upstream, alice, monkeypatch):
    monkeypatch.delenv("OTS_TAKLAB_VOICE_URL")
    for url in (LIST + "?channel=Echo", AUDIO):
        res = client.get(url)
        assert res.status_code == 404
        assert res.json["error"] == "Historia głosówek niedostępna na tym serwerze."


def test_registry_down_is_503(client, cert_user, upstream, alice):
    upstream.raise_error = requests.ConnectionError("boom")
    res = client.get(LIST + "?channel=Echo")
    assert res.status_code == 503
    assert res.json["error"] == "Rejestr głosu jest chwilowo niedostępny. Spróbuj za chwilę."
    assert client.get(AUDIO).status_code == 503


def test_registry_500_is_503(client, cert_user, upstream, alice):
    upstream.status = 500
    assert client.get(LIST + "?channel=Echo").status_code == 503
    assert client.get(AUDIO).status_code == 503


def test_audio_streams_ogg(client, cert_user, upstream, alice):
    upstream.content = b"OggS-audio-bytes"
    upstream.headers = {"Content-Type": "audio/ogg", "Content-Length": "16"}
    res = client.get(AUDIO)
    assert res.status_code == 200
    assert res.headers["Content-Type"] == "audio/ogg"
    assert res.headers["Cache-Control"] == "no-store"
    assert res.data == b"OggS-audio-bytes"
    call = upstream.calls[0]
    assert call["url"] == "http://e-voice:8080/api/v1/recordings/7/audio"
    assert call["headers"] == {"x-voice-token": TOKEN, "x-voice-user": "alice"}
    assert call["timeout"] == (5, 25) and call["stream"] is True


def test_audio_upstream_404_is_404(client, cert_user, upstream, alice):
    upstream.status = 404
    upstream.body = {"detail": "nope"}
    assert client.get(AUDIO).status_code == 404
