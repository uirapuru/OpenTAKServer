"""taklab: /api/taklab/vision/lab/snapshots - zrzuty klatek laboratorium (spec 2026-12-01-vision-lab-snapshots)."""
import importlib
import json
from unittest.mock import MagicMock

import pytest

from tests.test_taklab_vision_api import FakeResponse, add_recording, as_viewer, vision_env  # noqa: F401

OCR_MODULE = "opentakserver.blueprints.marti_api.taklab_ocr_marti_api"
JOB = "1b4e28ba-2fa1-11d2-883f-0016d3cca427"
BODY = {"jpeg_b64": "AAAA", "source": {"kind": "live", "path": "alice", "label": "Kamera"}}


@pytest.fixture(autouse=True)
def no_lab_cache(app):
    api_module = importlib.import_module("opentakserver.blueprints.ots_api.taklab_vision_api")
    api_module._LAB_STATUS.clear()
    yield
    api_module._LAB_STATUS.clear()


class Ocr:
    def __init__(self):
        self.calls = []
        self.answers = {"POST": (202, {"id": JOB, "status": "queued", "position": 1}),
                        "GET": (200, {"id": JOB, "status": "running"})}

    def __call__(self, method, url, timeout=None, **kwargs):
        self.calls.append({"method": method, "url": url, **kwargs})
        status, body = self.answers[method]
        res = MagicMock()
        res.status_code = status
        res.content = json.dumps(body).encode()
        res.json.return_value = body
        return res


@pytest.fixture
def ocr(monkeypatch):
    monkeypatch.setenv("OTS_TAKLAB_OCR_URL", "http://ocr:8000")
    monkeypatch.setenv("OTS_TAKLAB_OCR_TOKEN", "tok")
    monkeypatch.setenv("OTS_TAKLAB_OCR_CLIENT", "public")
    fake = Ocr()
    monkeypatch.setattr(importlib.import_module(OCR_MODULE).requests, "request", fake)
    return fake


def view(state="done", ocr_state=None, job=None):
    return {"id": 5, "state": state, "ocr": {"state": ocr_state, "text": None, "error": None, "job": job}}


ROUTES = [("GET", "/api/taklab/vision/lab/snapshots"), ("POST", "/api/taklab/vision/lab/snapshots"),
          ("GET", "/api/taklab/vision/lab/snapshots/5"), ("DELETE", "/api/taklab/vision/lab/snapshots/5"),
          ("GET", "/api/taklab/vision/lab/snapshots/5/image.jpg"),
          ("GET", "/api/taklab/vision/lab/snapshots/5/faces/0.jpg"),
          ("POST", "/api/taklab/vision/lab/snapshots/5/watch"), ("POST", "/api/taklab/vision/lab/snapshots/5/ocr")]


def test_snapshot_routes_admin_only(client, vision_env, as_viewer):
    fake, _ = vision_env
    as_viewer["name"] = "alice"
    for method, url in ROUTES:
        assert client.open(url, method=method, json={}).status_code == 403, url
    assert fake.calls == []


def test_snapshot_post_adds_author_and_source_account_live(client, vision_env, as_viewer):
    fake, _ = vision_env
    as_viewer["name"] = "admin"
    fake.routes[("GET", "/v1/env/streams")] = FakeResponse(200, {"streams": [{"path": "alice", "account": "alice"}]})
    fake.routes[("POST", "/v1/env/lab/snapshots")] = FakeResponse(201, {"id": 5})
    res = client.post("/api/taklab/vision/lab/snapshots", json=BODY | {"created_by": "ktos", "source_account": "x"})
    assert res.status_code == 201
    sent = fake.calls[-1][2]
    assert sent["created_by"] == "admin" and sent["source_account"] == "alice"
    assert sent["jpeg_b64"] == "AAAA" and sent["source"] == BODY["source"]


def test_snapshot_post_recording_account_from_registry(app, client, vision_env, as_viewer):
    fake, root = vision_env
    as_viewer["name"] = "admin"
    rec_id = add_recording(app, root)
    fake.routes[("POST", "/v1/env/lab/snapshots")] = FakeResponse(201, {"id": 5})
    src = {"kind": "recording", "recording_id": rec_id, "t_ms": 1200}
    client.post("/api/taklab/vision/lab/snapshots", json={"jpeg_b64": "AAAA", "source": src})
    sent = fake.calls[-1][2]
    assert sent["source_account"] == "alice" and sent["source"]["recording_id"] == rec_id


def test_snapshot_reads_forwarded(client, vision_env, as_viewer):
    fake, _ = vision_env
    as_viewer["name"] = "admin"
    fake.routes[("GET", "/v1/env/lab/snapshots")] = FakeResponse(200, {"snapshots": []})
    fake.routes[("GET", "/v1/env/lab/snapshots/5/image.jpg")] = FakeResponse(200, None, content=b"\xff\xd8x")
    fake.routes[("DELETE", "/v1/env/lab/snapshots/5")] = FakeResponse(204, None)
    assert client.get("/api/taklab/vision/lab/snapshots").json == {"snapshots": []}
    img = client.get("/api/taklab/vision/lab/snapshots/5/image.jpg")
    assert img.status_code == 200 and img.data == b"\xff\xd8x" and img.mimetype == "image/jpeg"
    assert client.delete("/api/taklab/vision/lab/snapshots/5").status_code == 204


def test_watch_created_by_is_viewer(client, vision_env, as_viewer):
    fake, _ = vision_env
    as_viewer["name"] = "admin"
    fake.routes[("POST", "/v1/env/lab/snapshots/5/watch")] = FakeResponse(201, {"id": 1})
    client.post("/api/taklab/vision/lab/snapshots/5/watch",
                json={"kind": "plate", "index": 0, "label": "Auto", "plate": "WX1", "created_by": "ktos"})
    assert fake.calls[-1][2] == {"kind": "plate", "index": 0, "label": "Auto", "plate": "WX1", "created_by": "admin"}


def test_ocr_submits_without_archive(client, vision_env, as_viewer, ocr):
    fake, _ = vision_env
    as_viewer["name"] = "admin"
    fake.routes[("GET", "/v1/env/lab/snapshots/5")] = FakeResponse(200, view())
    fake.routes[("GET", "/v1/env/lab/snapshots/5/image.jpg")] = FakeResponse(200, None, content=b"\xff\xd8\xffx")
    fake.routes[("PATCH", "/v1/env/lab/snapshots/5/ocr")] = FakeResponse(200, view(ocr_state="pending"))
    res = client.post("/api/taklab/vision/lab/snapshots/5/ocr")
    assert res.status_code == 200 and res.json["ocr"]["state"] == "pending"
    (sent,) = ocr.calls
    assert sent["method"] == "POST" and sent["url"] == "http://ocr:8000/v1/jobs"
    assert sent["headers"]["X-Taklab-Ocr-Archive"] == "no" and sent["headers"]["X-Taklab-Ocr-Account"] == "lab:snapshots"
    assert sent["data"] == b"\xff\xd8\xffx"
    patches = [c[2] for c in fake.calls if c[0] == "PATCH"]
    assert patches == [{"state": "pending", "claim": True}, {"state": "pending", "job": JOB}]


def test_ocr_twice_submits_once(client, vision_env, as_viewer, ocr):
    fake, _ = vision_env
    as_viewer["name"] = "admin"
    fake.routes[("GET", "/v1/env/lab/snapshots/5")] = FakeResponse(200, view(ocr_state="pending", job=JOB))
    fake.routes[("GET", "/v1/env/lab/snapshots/5/image.jpg")] = FakeResponse(200, None, content=b"\xff\xd8\xffx")
    res = client.post("/api/taklab/vision/lab/snapshots/5/ocr")
    assert res.status_code == 200
    assert [c["method"] for c in ocr.calls] == ["GET"]  # tylko pytanie o stan, bez nowego zadania


def test_ocr_off_409(client, vision_env, as_viewer, monkeypatch):
    as_viewer["name"] = "admin"
    monkeypatch.delenv("OTS_TAKLAB_OCR_URL", raising=False)
    res = client.post("/api/taklab/vision/lab/snapshots/5/ocr")
    assert res.status_code == 409 and res.json["error"] == "OCR niedostępny."


def test_get_finishes_ocr_when_job_done(client, vision_env, as_viewer, ocr):
    fake, _ = vision_env
    as_viewer["name"] = "admin"
    fake.routes[("GET", "/v1/env/lab/snapshots/5")] = FakeResponse(200, view(ocr_state="pending", job=JOB))
    fake.routes[("PATCH", "/v1/env/lab/snapshots/5/ocr")] = FakeResponse(200, view(ocr_state="done"))
    ocr.answers["GET"] = (200, {"id": JOB, "status": "done", "text": "STOP"})
    res = client.get("/api/taklab/vision/lab/snapshots/5")
    assert res.json["ocr"]["state"] == "done"
    assert ocr.calls[-1]["url"] == f"http://ocr:8000/v1/jobs/{JOB}"
    assert fake.calls[-1][2] == {"state": "done", "text": "STOP"}


def test_get_marks_ocr_failed(client, vision_env, as_viewer, ocr):
    fake, _ = vision_env
    as_viewer["name"] = "admin"
    fake.routes[("GET", "/v1/env/lab/snapshots/5")] = FakeResponse(200, view(ocr_state="pending", job=JOB))
    fake.routes[("PATCH", "/v1/env/lab/snapshots/5/ocr")] = FakeResponse(200, view(ocr_state="failed"))
    ocr.answers["GET"] = (200, {"id": JOB, "status": "error", "error": "Model nie odpowiedział."})
    client.get("/api/taklab/vision/lab/snapshots/5")
    assert fake.calls[-1][2] == {"state": "failed", "error": "Model nie odpowiedział."}


def test_status_has_ocr_flag(client, vision_env, as_viewer, ocr):
    as_viewer["name"] = "admin"
    assert client.get("/api/taklab/vision/status").json["ocr"] is True


def test_ocr_claim_lost_submits_nothing(client, vision_env, as_viewer, ocr):
    """Dwa kliknięcia naraz: drugie przegrywa zajęcie w usłudze i nie zleca drugiego zadania."""
    fake, _ = vision_env
    as_viewer["name"] = "admin"
    fake.routes[("GET", "/v1/env/lab/snapshots/5")] = FakeResponse(200, view())
    fake.routes[("PATCH", "/v1/env/lab/snapshots/5/ocr")] = FakeResponse(409, view(ocr_state="pending") | {"error": "Odczyt tekstu już trwa."})
    res = client.post("/api/taklab/vision/lab/snapshots/5/ocr")
    assert res.status_code == 200 and res.json["ocr"]["state"] == "pending"
    assert ocr.calls == []


def test_ocr_submit_failure_marks_failed(client, vision_env, as_viewer, ocr):
    fake, _ = vision_env
    as_viewer["name"] = "admin"
    fake.routes[("GET", "/v1/env/lab/snapshots/5")] = FakeResponse(200, view())
    fake.routes[("GET", "/v1/env/lab/snapshots/5/image.jpg")] = FakeResponse(200, None, content=b"\xff\xd8\xffx")
    fake.routes[("PATCH", "/v1/env/lab/snapshots/5/ocr")] = FakeResponse(200, view(ocr_state="pending"))
    ocr.answers["POST"] = (429, {"error": "Masz już 3 zadania w kolejce."})
    res = client.post("/api/taklab/vision/lab/snapshots/5/ocr")
    assert res.status_code == 429 and "3 zadania" in res.json["error"]
    patches = [c[2] for c in fake.calls if c[0] == "PATCH"]
    assert patches[-1]["state"] == "failed" and "3 zadania" in patches[-1]["error"]
