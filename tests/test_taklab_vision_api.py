"""taklab: /api/taklab/vision - trasy administratora i plik nagrania po podpisie."""
import importlib
import time
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import pytest
import requests

from opentakserver import taklab_vision as tv

from tests.test_taklab_recordings import make_user

HOST = "public-ots.taklab.eu"
TOKEN = "vision-token"
DATA = bytes(range(256)) * 8


class FakeResponse:
    def __init__(self, status=200, body=None, content=b""):
        self.status_code = status
        self._body = body
        self.content = content

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body


class FakeSession:
    def __init__(self):
        self.calls = []
        self.routes = {}
        self.down = False

    def request(self, method, url, headers=None, json=None, **kwargs):
        if self.down:
            raise requests.ConnectionError("boom")
        self.calls.append((method, url, json))
        path = urlparse(url).path
        return self.routes.get((method, path), FakeResponse(404, {"error": "brak"}))


@pytest.fixture
def vision_env(monkeypatch, tmp_path):
    root = tmp_path / "recordings"
    root.mkdir()
    monkeypatch.setenv("OTS_TAKLAB_RECORDINGS_DIR", str(root))
    monkeypatch.setenv("OTS_TAKLAB_RECORDINGS_MIN_FREE_BYTES", "0")
    monkeypatch.setenv("OTS_TAKLAB_VISION_URL", "http://vision")
    monkeypatch.setenv("OTS_TAKLAB_VISION_TOKEN", TOKEN)
    monkeypatch.setenv("OTS_TAKLAB_VISION_CLIENT", "public")
    monkeypatch.setenv("OTS_TAKLAB_HOST", HOST)
    fake = FakeSession()
    monkeypatch.setattr(tv, "_session", fake)
    return fake, root


@pytest.fixture
def as_viewer(app, monkeypatch):
    api_module = importlib.import_module("opentakserver.blueprints.ots_api.taklab_vision_api")
    make_user(app, "admin", admin=True)
    make_user(app, "alice")
    current = {"name": None}

    def viewer():
        if current["name"] is None:
            return None
        return app.security.datastore.find_user(username=current["name"])

    monkeypatch.setattr(api_module, "_viewer", viewer)
    return current


def add_recording(app, root, kind="video", state="ready", deleted=False, with_file=True, name="Nagranie A",
                  minutes_ago=10):
    from opentakserver.extensions import db
    from opentakserver.models.TaklabRecording import TaklabRecording

    rec_id = str(uuid.uuid4())
    rel = f"{rec_id}.mp4"
    if with_file:
        (root / rel).write_bytes(DATA)
    start = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=minutes_ago)
    with app.app_context():
        rec = TaklabRecording()
        rec.id, rec.kind, rec.state, rec.deleted = rec_id, kind, state, deleted
        rec.name, rec.account = name, "alice"
        rec.started_at, rec.ended_at = start, start + timedelta(seconds=90)
        rec.created_at = start
        rec.file_path, rec.mime = rel, "video/mp4"
        db.session.add(rec)
        db.session.commit()
    return rec_id


def signed_path(rec_id, now=None, token=TOKEN):
    cfg = tv.VisionSettings("http://vision", token, "public", HOST)
    url = tv.signed_file_url(cfg, rec_id, now if now is not None else time.time())
    parsed = urlparse(url)
    return f"{parsed.path}?{parsed.query}"


def test_routes_need_admin(client, vision_env, as_viewer):
    assert client.get("/api/taklab/vision/sources").status_code == 401
    as_viewer["name"] = "alice"
    for method, url in (
        ("get", "/api/taklab/vision/sources"),
        ("get", "/api/taklab/vision/analyses"),
        ("post", "/api/taklab/vision/analyses"),
        ("post", "/api/taklab/vision/analyses/1/stop"),
    ):
        res = getattr(client, method)(url)
        assert res.status_code == 403, url
        assert res.json["error"] == "Analiza wideo jest dostępna tylko dla administratora."


def test_status_reports_enabled_and_disabled(client, vision_env, as_viewer, monkeypatch):
    as_viewer["name"] = "admin"
    assert client.get("/api/taklab/vision/status").json == {"enabled": True}
    monkeypatch.setenv("OTS_TAKLAB_VISION_TOKEN", "")
    res = client.get("/api/taklab/vision/status")
    assert res.status_code == 200 and res.json == {"enabled": False}
    assert client.get("/api/taklab/vision/sources").status_code == 404


def test_sources_list_live_from_service_and_ready_videos_only(app, client, vision_env, as_viewer):
    fake, root = vision_env
    as_viewer["name"] = "admin"
    fake.routes[("GET", "/v1/env/streams")] = FakeResponse(200, {"streams": [{"path": "alice"}]})
    good = add_recording(app, root, minutes_ago=5)
    older = add_recording(app, root, name="", minutes_ago=30)
    add_recording(app, root, kind="voice")
    add_recording(app, root, state="recording")
    add_recording(app, root, deleted=True)
    add_recording(app, root, with_file=False)
    res = client.get("/api/taklab/vision/sources")
    assert res.status_code == 200
    assert res.json["live"] == [{"path": "alice"}]
    assert [r["id"] for r in res.json["recordings"]] == [good, older]
    first = res.json["recordings"][0]
    assert first["name"] == "Nagranie A" and first["account"] == "alice" and first["duration_s"] == 90.0
    assert res.json["recordings"][1]["name"]


def test_start_recording_analysis_sends_signed_url_and_creator(app, client, vision_env, as_viewer):
    fake, root = vision_env
    as_viewer["name"] = "admin"
    rec_id = add_recording(app, root)
    fake.routes[("POST", "/v1/env/analyses")] = FakeResponse(201, {"id": 7, "state": "queued"})
    res = client.post("/api/taklab/vision/analyses", json={"source": "recording", "recording_id": rec_id})
    assert res.status_code == 201 and res.json["id"] == 7
    method, url, body = fake.calls[-1]
    # Keys read by the service start route (taklab vision server.py start_analysis).
    assert set(body) == {"source", "recording_id", "label", "account", "started_at", "duration_s", "url",
                         "created_by"}
    assert body["source"] == "recording" and body["recording_id"] == rec_id
    assert body["created_by"] == "admin" and body["label"] == "Nagranie A"
    assert body["account"] == "alice" and body["duration_s"] == 90.0
    assert body["url"].startswith(f"https://{HOST}/api/taklab/vision/recordings/")
    assert isinstance(body["started_at"], float)


def test_start_recording_without_host_409(app, client, vision_env, as_viewer, monkeypatch):
    fake, root = vision_env
    as_viewer["name"] = "admin"
    rec_id = add_recording(app, root)
    monkeypatch.setenv("OTS_TAKLAB_HOST", "")
    res = client.post("/api/taklab/vision/analyses", json={"source": "recording", "recording_id": rec_id})
    assert res.status_code == 409
    assert res.json["error"] == "Serwer nie ma publicznego adresu, więc nagrań nie da się analizować."
    assert fake.calls == []


def test_start_recording_unknown_404(client, vision_env, as_viewer):
    as_viewer["name"] = "admin"
    res = client.post("/api/taklab/vision/analyses", json={"source": "recording", "recording_id": "nope"})
    assert res.status_code == 404 and res.json["error"] == "Nie ma takiego nagrania."


def test_start_live_passes_path(client, vision_env, as_viewer):
    fake, _ = vision_env
    as_viewer["name"] = "admin"
    fake.routes[("POST", "/v1/env/analyses")] = FakeResponse(201, {"id": 3})
    res = client.post("/api/taklab/vision/analyses", json={"source": "live", "path": "alice"})
    assert res.status_code == 201
    assert fake.calls[-1][2] == {"source": "live", "path": "alice", "created_by": "admin"}


def test_bad_start_body_400(client, vision_env, as_viewer):
    as_viewer["name"] = "admin"
    for body in ({}, {"source": "x"}, {"source": "live"}):
        res = client.post("/api/taklab/vision/analyses", json=body)
        assert res.status_code == 400 and res.json["error"] == "Wybierz transmisję albo nagranie."


def test_faces_thumb_urls_point_at_ots(client, vision_env, as_viewer):
    fake, _ = vision_env
    as_viewer["name"] = "admin"
    fake.routes[("GET", "/v1/env/analyses/5/faces")] = FakeResponse(
        200, {"items": [{"id": 2, "thumb_url": "/v1/env/analyses/5/persons/2/thumb.jpg"}]}
    )
    res = client.get("/api/taklab/vision/analyses/5/faces")
    assert res.json["items"][0]["thumb_url"] == "/api/taklab/vision/analyses/5/persons/2/thumb.jpg"


def test_plates_thumb_urls_point_at_ots_and_need_admin(client, vision_env, as_viewer):
    fake, _ = vision_env
    fake.routes[("GET", "/v1/env/analyses/5/plates")] = FakeResponse(
        200, {"items": [{"id": 2, "plate": "WX1234A", "thumb_url": "/v1/env/sightings/7/face.jpg"}]}
    )
    assert client.get("/api/taklab/vision/analyses/5/plates").status_code == 401
    as_viewer["name"] = "admin"
    res = client.get("/api/taklab/vision/analyses/5/plates")
    assert res.status_code == 200
    assert res.json["items"][0]["thumb_url"] == "/api/taklab/vision/sightings/7/face.jpg"


def test_thumb_proxied_without_caching(client, vision_env, as_viewer):
    fake, _ = vision_env
    as_viewer["name"] = "admin"
    fake.routes[("GET", "/v1/env/analyses/5/persons/2/thumb.jpg")] = FakeResponse(200, content=b"\xff\xd8jpg")
    res = client.get("/api/taklab/vision/analyses/5/persons/2/thumb.jpg")
    assert res.status_code == 200 and res.data == b"\xff\xd8jpg"
    assert res.mimetype == "image/jpeg" and res.headers["Cache-Control"] == "private, no-store"


def test_service_down_503(client, vision_env, as_viewer):
    fake, _ = vision_env
    as_viewer["name"] = "admin"
    fake.down = True
    res = client.get("/api/taklab/vision/analyses")
    assert res.status_code == 503 and res.json["error"] == "Usługa analizy wideo nie odpowiada."


def test_service_error_passes_status_and_message(client, vision_env, as_viewer):
    fake, _ = vision_env
    as_viewer["name"] = "admin"
    fake.routes[("POST", "/v1/env/analyses")] = FakeResponse(409, {"error": "Ta transmisja jest już analizowana."})
    res = client.post("/api/taklab/vision/analyses", json={"source": "live", "path": "alice"})
    assert res.status_code == 409 and res.json["error"] == "Ta transmisja jest już analizowana."


def test_file_route_serves_with_valid_signature_and_range(app, client, vision_env):
    _, root = vision_env
    rec_id = add_recording(app, root)
    res = client.get(signed_path(rec_id))
    assert res.status_code == 200 and res.data == DATA
    assert res.headers["Cache-Control"] == "private, no-store"
    assert res.headers["X-Accel-Buffering"] == "no"
    part = client.get(signed_path(rec_id), headers={"Range": "bytes=0-9"})
    assert part.status_code == 206 and part.data == DATA[:10]


def test_file_route_rejects_bad_signatures(app, client, vision_env):
    _, root = vision_env
    rec_id = add_recording(app, root)
    other = add_recording(app, root)
    good = signed_path(rec_id)
    assert client.get(signed_path(other).replace(other, rec_id)).status_code == 403
    tampered = good[:-1] + ("0" if good[-1] != "0" else "1")
    assert client.get(tampered).status_code == 403
    assert client.get(signed_path(rec_id, now=time.time() - tv.FILE_URL_TTL_S - 100)).status_code == 403
    assert client.get(signed_path(rec_id, now=time.time() + 2 * tv.FILE_URL_TTL_S)).status_code == 403
    assert client.get(signed_path(rec_id, token="inny")).status_code == 403
    assert client.get(f"/api/taklab/vision/recordings/{rec_id}/file").status_code == 403
    res = client.get(tampered)
    assert res.json["error"] == "Podpis adresu jest nieprawidłowy albo wygasł."


def test_file_route_404_for_unavailable_recordings(app, client, vision_env):
    _, root = vision_env
    for kwargs in ({"deleted": True}, {"kind": "voice"}, {"state": "recording"}, {"with_file": False}):
        rec_id = add_recording(app, root, **kwargs)
        assert client.get(signed_path(rec_id)).status_code == 404, kwargs


def test_file_route_404_when_analysis_disabled(app, client, vision_env, monkeypatch):
    _, root = vision_env
    rec_id = add_recording(app, root)
    path = signed_path(rec_id)
    monkeypatch.setenv("OTS_TAKLAB_VISION_TOKEN", "")
    assert client.get(path).status_code == 404


def test_overlay_passes_delay_and_needs_admin(client, vision_env, as_viewer):
    fake, _ = vision_env
    as_viewer["name"] = "alice"
    assert client.get("/api/taklab/vision/analyses/5/overlay").status_code == 403
    as_viewer["name"] = "admin"
    body = {"running": True, "state": "running", "at": 1.0, "faces": [{"box": [0.1, 0.1, 0.2, 0.2],
                                                                        "state": "new"}]}
    fake.routes[("GET", "/v1/env/analyses/5/overlay")] = FakeResponse(200, body)
    res = client.get("/api/taklab/vision/analyses/5/overlay?delay=2.5")
    assert res.status_code == 200 and res.json == body
    assert fake.calls[-1][1].endswith("/v1/env/analyses/5/overlay?delay=2.50")
    for bad in ("x", "nan", "-1", "99"):
        client.get(f"/api/taklab/vision/analyses/5/overlay?delay={bad}")
        assert fake.calls[-1][1].endswith("?delay=0.00"), bad


def test_sighting_images_proxied_for_admin_only(client, vision_env, as_viewer):
    fake, _ = vision_env
    as_viewer["name"] = "alice"
    assert client.get("/api/taklab/vision/sightings/7/frame.jpg").status_code == 403
    as_viewer["name"] = "admin"
    fake.routes[("GET", "/v1/env/sightings/7/frame.jpg")] = FakeResponse(200, content=b"\xff\xd8frame")
    fake.routes[("GET", "/v1/env/sightings/7/face.jpg")] = FakeResponse(200, content=b"\xff\xd8face")
    res = client.get("/api/taklab/vision/sightings/7/frame.jpg")
    assert res.data == b"\xff\xd8frame" and res.headers["Cache-Control"] == "private, no-store"
    assert client.get("/api/taklab/vision/sightings/7/face.jpg").data == b"\xff\xd8face"
    assert client.get("/api/taklab/vision/sightings/8/frame.jpg").status_code == 404
    assert client.get("/api/taklab/vision/sightings/7/body.jpg").status_code == 404


# --- szablony analizy i lista szukanych -------------------------------------------------------------

JPEG = b"\xff\xd8\xff\xe0" + b"x" * 64


class RecordingSession(FakeSession):
    """FakeSession, który zapamiętuje też nagłówki i surowe ciało ostatniego wywołania."""

    def request(self, method, url, headers=None, json=None, data=None, **kwargs):
        self.last = {"headers": headers, "data": data, "json": json}
        return super().request(method, url, headers=headers, json=json)


@pytest.fixture
def rec_env(vision_env, monkeypatch):
    fake, root = vision_env
    session = RecordingSession()
    session.routes = fake.routes
    monkeypatch.setattr(tv, "_session", session)
    return session


GET_ROUTES = [
    ("/api/taklab/vision/templates", "/v1/env/templates"),
    ("/api/taklab/vision/analyses/4/objects", "/v1/env/analyses/4/objects"),
    ("/api/taklab/vision/analyses/4/counts", "/v1/env/analyses/4/counts"),
    ("/api/taklab/vision/analyses/4/motions", "/v1/env/analyses/4/motions"),
    ("/api/taklab/vision/watchlist", "/v1/env/watchlist"),
    ("/api/taklab/vision/alerts?after=9", "/v1/env/alerts"),
]
JPEG_ROUTES = [
    ("/api/taklab/vision/objects/3/crop.jpg", "/v1/env/objects/3/crop.jpg"),
    ("/api/taklab/vision/objects/3/frame.jpg", "/v1/env/objects/3/frame.jpg"),
    ("/api/taklab/vision/motions/5/frame.jpg", "/v1/env/motions/5/frame.jpg"),
    ("/api/taklab/vision/watchlist/2/thumb.jpg", "/v1/env/watchlist/2/thumb.jpg"),
]


def test_new_routes_need_admin(client, rec_env, as_viewer):
    assert client.get("/api/taklab/vision/templates").status_code == 401
    as_viewer["name"] = "alice"
    for url, _ in GET_ROUTES + JPEG_ROUTES:
        assert client.get(url).status_code == 403, url
    for method, url in (
        ("post", "/api/taklab/vision/watchlist"),
        ("post", "/api/taklab/vision/watchlist/photo"),
        ("patch", "/api/taklab/vision/watchlist/2"),
        ("delete", "/api/taklab/vision/watchlist/2"),
    ):
        assert getattr(client, method)(url).status_code == 403, url
    assert rec_env.calls == []


@pytest.mark.parametrize("ots_url,service_path", GET_ROUTES)
def test_get_routes_forward_to_service(client, rec_env, as_viewer, ots_url, service_path):
    as_viewer["name"] = "admin"
    rec_env.routes[("GET", service_path)] = FakeResponse(200, {"ok": True})
    res = client.get(ots_url)
    assert res.status_code == 200 and res.json == {"ok": True}
    method, url, _ = rec_env.calls[-1]
    assert method == "GET" and urlparse(url).path == service_path
    assert rec_env.last["headers"]["Authorization"] == f"Bearer {TOKEN}"
    assert rec_env.last["headers"]["X-Taklab-Vision-Client"] == "public"


def test_alerts_forwards_after(client, rec_env, as_viewer):
    as_viewer["name"] = "admin"
    rec_env.routes[("GET", "/v1/env/alerts")] = FakeResponse(200, {"alerts": [], "last_id": 9})
    client.get("/api/taklab/vision/alerts?after=9")
    assert urlparse(rec_env.calls[-1][1]).query == "after=9"
    client.get("/api/taklab/vision/alerts")
    assert urlparse(rec_env.calls[-1][1]).query == ""
    assert client.get("/api/taklab/vision/alerts?after=abc").status_code == 400


def test_alerts_forwards_analysis(client, rec_env, as_viewer):
    as_viewer["name"] = "admin"
    rec_env.routes[("GET", "/v1/env/alerts")] = FakeResponse(200, {"alerts": [], "last_id": 9})
    client.get("/api/taklab/vision/alerts?after=9&analysis=4")
    assert urlparse(rec_env.calls[-1][1]).query == "after=9&analysis=4"
    client.get("/api/taklab/vision/alerts?analysis=4")
    assert urlparse(rec_env.calls[-1][1]).query == "analysis=4"
    assert client.get("/api/taklab/vision/alerts?analysis=abc").status_code == 400


@pytest.mark.parametrize("ots_url,service_path", JPEG_ROUTES)
def test_jpeg_routes_forward(client, rec_env, as_viewer, ots_url, service_path):
    as_viewer["name"] = "admin"
    rec_env.routes[("GET", service_path)] = FakeResponse(200, content=JPEG)
    res = client.get(ots_url)
    assert res.status_code == 200 and res.data == JPEG and res.mimetype == "image/jpeg"
    assert res.headers["Cache-Control"] == "private, no-store"
    rec_env.routes[("GET", service_path)] = FakeResponse(404, {"error": "Brak zdjęcia."})
    res = client.get(ots_url)
    assert res.status_code == 404 and res.json["error"] == "Brak zdjęcia."


def test_item_urls_point_at_ots(client, rec_env, as_viewer):
    as_viewer["name"] = "admin"
    rec_env.routes[("GET", "/v1/env/analyses/4/objects")] = FakeResponse(
        200, {"items": [{"id": 3, "crop_url": "/v1/env/objects/3/crop.jpg",
                         "frame_url": "/v1/env/objects/3/frame.jpg"}]})
    rec_env.routes[("GET", "/v1/env/watchlist")] = FakeResponse(
        200, {"items": [{"id": 2, "thumb_url": "/v1/env/watchlist/2/thumb.jpg"}, {"id": 3, "thumb_url": None}]})
    item = client.get("/api/taklab/vision/analyses/4/objects").json["items"][0]
    assert item["crop_url"] == "/api/taklab/vision/objects/3/crop.jpg"
    assert item["frame_url"] == "/api/taklab/vision/objects/3/frame.jpg"
    items = client.get("/api/taklab/vision/watchlist").json["items"]
    assert items[0]["thumb_url"] == "/api/taklab/vision/watchlist/2/thumb.jpg" and items[1]["thumb_url"] is None


def test_watchlist_create_overrides_created_by(client, rec_env, as_viewer):
    as_viewer["name"] = "admin"
    rec_env.routes[("POST", "/v1/env/watchlist")] = FakeResponse(201, {"id": 1})
    res = client.post("/api/taklab/vision/watchlist",
                      json={"kind": "plate", "plate": "WX1234A", "created_by": "podszywacz"})
    assert res.status_code == 201
    assert rec_env.calls[-1][2] == {"kind": "plate", "plate": "WX1234A", "created_by": "admin"}
    rec_env.routes[("POST", "/v1/env/watchlist")] = FakeResponse(422, {"error": "Zły rodzaj."})
    res = client.post("/api/taklab/vision/watchlist", json={"kind": "x"})
    assert res.status_code == 422 and res.json["error"] == "Zły rodzaj."
    rec_env.routes[("POST", "/v1/env/watchlist")] = FakeResponse(200, {"id": 1})
    assert client.post("/api/taklab/vision/watchlist", json={"kind": "plate"}).status_code == 200


def test_watchlist_patch_and_delete(client, rec_env, as_viewer):
    as_viewer["name"] = "admin"
    rec_env.routes[("PATCH", "/v1/env/watchlist/2")] = FakeResponse(200, {"id": 2, "enabled": False})
    res = client.patch("/api/taklab/vision/watchlist/2", json={"enabled": False})
    assert res.status_code == 200 and rec_env.calls[-1][0] == "PATCH"
    assert rec_env.calls[-1][2] == {"enabled": False}
    rec_env.routes[("DELETE", "/v1/env/watchlist/2")] = FakeResponse(204)
    res = client.delete("/api/taklab/vision/watchlist/2")
    assert res.status_code == 204 and res.data == b""
    assert rec_env.calls[-1][0] == "DELETE"
    rec_env.routes[("DELETE", "/v1/env/watchlist/9")] = FakeResponse(404, {"error": "Nie ma takiego wpisu."})
    res = client.delete("/api/taklab/vision/watchlist/9")
    assert res.status_code == 404 and res.json["error"] == "Nie ma takiego wpisu."


def test_watchlist_photo_forwards_raw_body_and_account(client, rec_env, as_viewer):
    as_viewer["name"] = "admin"
    rec_env.routes[("POST", "/v1/env/watchlist/photo")] = FakeResponse(201, {"id": 5})
    res = client.post("/api/taklab/vision/watchlist/photo", data=JPEG,
                      headers={"Content-Type": "image/jpeg", "X-Label": "J%C3%B3zef",
                               "X-Created-By": "podszywacz"})
    assert res.status_code == 201
    sent = rec_env.last
    assert sent["data"] == JPEG
    assert sent["headers"]["Content-Type"] == "image/jpeg"
    assert sent["headers"]["X-Label"] == "J%C3%B3zef"
    assert sent["headers"]["X-Created-By"] == "admin"
    assert sent["headers"]["Authorization"] == f"Bearer {TOKEN}"


def test_watchlist_photo_encodes_created_by(client, rec_env, as_viewer, app):
    make_user(app, "Żaneta", admin=True)
    as_viewer["name"] = "Żaneta"
    rec_env.routes[("POST", "/v1/env/watchlist/photo")] = FakeResponse(201, {"id": 5})
    client.post("/api/taklab/vision/watchlist/photo", data=JPEG, headers={"Content-Type": "image/png"})
    assert rec_env.last["headers"]["X-Created-By"] == "%C5%BBaneta"
    assert rec_env.last["headers"]["X-Label"] == ""


def test_watchlist_photo_too_large_413_without_service_call(client, rec_env, as_viewer):
    as_viewer["name"] = "admin"
    big = b"\xff\xd8\xff" + b"0" * (6 * 1024 * 1024)
    res = client.post("/api/taklab/vision/watchlist/photo", data=big, headers={"Content-Type": "image/jpeg"})
    assert res.status_code == 413 and res.json["error"]
    assert rec_env.calls == []


def test_watchlist_photo_service_errors_pass_through(client, rec_env, as_viewer):
    as_viewer["name"] = "admin"
    rec_env.routes[("POST", "/v1/env/watchlist/photo")] = FakeResponse(415, {"error": "Tylko JPEG lub PNG."})
    res = client.post("/api/taklab/vision/watchlist/photo", data=b"abc", headers={"Content-Type": "text/plain"})
    assert res.status_code == 415 and res.json["error"] == "Tylko JPEG lub PNG."


def test_start_analysis_forwards_template_and_params(client, rec_env, as_viewer):
    as_viewer["name"] = "admin"
    rec_env.routes[("POST", "/v1/env/analyses")] = FakeResponse(201, {"id": 8})
    params = {"objects": ["nóż"], "alert": True}
    res = client.post("/api/taklab/vision/analyses",
                      json={"source": "live", "path": "alice", "template": "objects", "params": params})
    assert res.status_code == 201
    assert rec_env.calls[-1][2] == {"source": "live", "path": "alice", "created_by": "admin",
                                    "template": "objects", "params": params}
    rec_env.routes[("POST", "/v1/env/analyses")] = FakeResponse(400, {"error": "Zły szablon."})
    res = client.post("/api/taklab/vision/analyses", json={"source": "live", "path": "alice", "template": "x"})
    assert res.status_code == 400 and res.json["error"] == "Zły szablon."


def test_start_recording_forwards_template_and_params(app, client, rec_env, as_viewer, vision_env):
    _, root = vision_env
    as_viewer["name"] = "admin"
    rec_id = add_recording(app, root)
    rec_env.routes[("POST", "/v1/env/analyses")] = FakeResponse(201, {"id": 9})
    client.post("/api/taklab/vision/analyses",
                json={"source": "recording", "recording_id": rec_id, "template": "count", "params": {"a": 1}})
    body = rec_env.calls[-1][2]
    assert body["template"] == "count" and body["params"] == {"a": 1} and body["created_by"] == "admin"


def test_watchlist_photo_streamed_too_large_413(client, rec_env, as_viewer):
    import io

    as_viewer["name"] = "admin"
    big = b"\xff\xd8\xff" + b"0" * (6 * 1024 * 1024)
    res = client.post("/api/taklab/vision/watchlist/photo", input_stream=io.BytesIO(big),
                      environ_overrides={"CONTENT_LENGTH": "", "wsgi.input_terminated": True}, headers={"Content-Type": "image/jpeg"})
    assert res.status_code == 413 and res.json["error"]
    assert rec_env.calls == []


def test_watchlist_photo_without_content_type_omits_header(client, rec_env, as_viewer):
    as_viewer["name"] = "admin"
    rec_env.routes[("POST", "/v1/env/watchlist/photo")] = FakeResponse(415, {"error": "Tylko JPEG lub PNG."})
    client.post("/api/taklab/vision/watchlist/photo", data=b"abc", headers={"Content-Type": ""})
    assert "Content-Type" not in rec_env.last["headers"]


def test_motions_frame_urls_point_at_ots(client, rec_env, as_viewer):
    as_viewer["name"] = "admin"
    rec_env.routes[("GET", "/v1/env/analyses/4/motions")] = FakeResponse(
        200, {"items": [{"id": 5, "frame_url": "/v1/env/motions/5/frame.jpg"}]})
    item = client.get("/api/taklab/vision/analyses/4/motions").json["items"][0]
    assert item["frame_url"] == "/api/taklab/vision/motions/5/frame.jpg"
