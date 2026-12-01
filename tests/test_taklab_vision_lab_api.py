"""taklab: /api/taklab/vision/lab - laboratorium wizji, tylko administrator (spec 2026-11-29-vision-lab)."""
import importlib

import pytest

from tests.test_taklab_vision_api import HOST, FakeResponse, add_recording, as_viewer, vision_env  # noqa: F401

LAB_ROUTES = [
    ("GET", "/api/taklab/vision/lab/templates"), ("POST", "/api/taklab/vision/lab/templates"),
    ("PATCH", "/api/taklab/vision/lab/templates/3"), ("DELETE", "/api/taklab/vision/lab/templates/3"),
    ("GET", "/api/taklab/vision/lab/runs"), ("POST", "/api/taklab/vision/lab/runs"),
    ("GET", "/api/taklab/vision/lab/runs/4"), ("POST", "/api/taklab/vision/lab/runs/4/stop"),
    ("GET", "/api/taklab/vision/lab/runs/4/frames"), ("GET", "/api/taklab/vision/lab/runs/4/live"),
    ("GET", "/api/taklab/vision/lab/compare?a=1&b=2"),
]


@pytest.fixture(autouse=True)
def no_lab_cache(app):
    api_module = importlib.import_module("opentakserver.blueprints.ots_api.taklab_vision_api")
    api_module._LAB_STATUS.clear()
    yield
    api_module._LAB_STATUS.clear()


def call(client, method, url, **kw):
    return client.open(url, method=method, **kw)


def test_plain_account_gets_403_everywhere(client, vision_env, as_viewer):
    fake, _ = vision_env
    as_viewer["name"] = "alice"
    for method, url in LAB_ROUTES:
        assert call(client, method, url, json={}).status_code == 403, url
    assert fake.calls == []


def test_admin_requests_forwarded_one_to_one(client, vision_env, as_viewer):
    fake, _ = vision_env
    as_viewer["name"] = "admin"
    for method, url in LAB_ROUTES:
        path = url.split("?")[0].replace("/api/taklab/vision/", "/v1/env/")
        fake.routes[(method, path)] = FakeResponse(200, {"ok": url})
    for method, url in LAB_ROUTES:
        if method == "POST" and url.endswith("/runs"):
            continue  # osobny test: OTS buduje źródło
        res = call(client, method, url, json={"name": "x", "definition": {"steps": []}})
        assert res.status_code == 200 and res.json == {"ok": url}, url
        sent = fake.calls[-1]
        assert sent[0] == method and sent[1].endswith(url.replace("/api/taklab/vision/", "/v1/env/")), url


def test_frames_window_forwarded_as_integers(client, vision_env, as_viewer):
    fake, _ = vision_env
    as_viewer["name"] = "admin"
    fake.routes[("GET", "/v1/env/lab/runs/4/frames")] = FakeResponse(200, {"frames": []})
    client.get("/api/taklab/vision/lab/runs/4/frames?from_ms=200&to_ms=5000")
    assert fake.calls[-1][1].endswith("/v1/env/lab/runs/4/frames?from_ms=200&to_ms=5000")
    res = client.get("/api/taklab/vision/lab/runs/4/frames?from_ms=x")
    assert res.status_code == 400


def test_compare_needs_two_numbers(client, vision_env, as_viewer):
    as_viewer["name"] = "admin"
    assert client.get("/api/taklab/vision/lab/compare?a=1").status_code == 400
    assert client.get("/api/taklab/vision/lab/compare?a=1&b=x").status_code == 400


def test_template_created_by_is_viewer(client, vision_env, as_viewer):
    fake, _ = vision_env
    as_viewer["name"] = "admin"
    fake.routes[("POST", "/v1/env/lab/templates")] = FakeResponse(201, {"id": 9})
    res = client.post("/api/taklab/vision/lab/templates", json={"name": "moj", "definition": {"steps": []},
                                                               "params_schema": {}, "created_by": "ktos"})
    assert res.status_code == 201
    assert fake.calls[-1][2] == {"name": "moj", "description": "", "definition": {"steps": []},
                                 "params_schema": {}, "created_by": "admin"}


def test_start_recording_run_signs_url(app, client, vision_env, as_viewer):
    fake, root = vision_env
    as_viewer["name"] = "admin"
    rec_id = add_recording(app, root)
    fake.routes[("POST", "/v1/env/lab/runs")] = FakeResponse(201, {"runs": [{"id": 1}]})
    a = {"engine": "worker", "template": "identify", "params": {}}
    b = {"engine": "inference", "template_id": 2, "params": {"confidence": 0.5}}
    res = client.post("/api/taklab/vision/lab/runs", json={"source": {"kind": "recording", "recording_id": rec_id,
                                                                      "url": "https://zly/adres"},
                                                           "a": a, "b": b, "created_by": "ktos"})
    assert res.status_code == 201
    body = fake.calls[-1][2]
    assert body["created_by"] == "admin" and body["a"] == a and body["b"] == b
    src = body["source"]
    assert src["kind"] == "recording" and src["recording_id"] == rec_id and src["label"] == "Nagranie A"
    assert src["url"].startswith(f"https://{HOST}/api/taklab/vision/recordings/") and src["duration_s"] == 90.0


def test_start_live_run_passes_path_and_duration(client, vision_env, as_viewer):
    fake, _ = vision_env
    as_viewer["name"] = "admin"
    fake.routes[("POST", "/v1/env/lab/runs")] = FakeResponse(201, {"runs": []})
    client.post("/api/taklab/vision/lab/runs", json={"source": {"kind": "live", "path": "alice"},
                                                     "a": {"engine": "worker", "template": "identify"},
                                                     "duration_s": 900})
    body = fake.calls[-1][2]
    assert body["source"] == {"kind": "live", "path": "alice"} and body["duration_s"] == 900
    assert body["b"] is None


def test_start_run_bad_source(client, vision_env, as_viewer):
    fake, _ = vision_env
    as_viewer["name"] = "admin"
    for body in ({}, {"source": "live"}, {"source": {"kind": "live"}}, {"source": {"kind": "x"}}):
        assert client.post("/api/taklab/vision/lab/runs", json=body).status_code == 400
    res = client.post("/api/taklab/vision/lab/runs", json={"source": {"kind": "recording", "recording_id": "nope"}})
    assert res.status_code == 404
    assert fake.calls == []


def test_service_error_message_passed(client, vision_env, as_viewer):
    fake, _ = vision_env
    as_viewer["name"] = "admin"
    fake.routes[("POST", "/v1/env/lab/templates")] = FakeResponse(400, {"error": "Szablon odrzucony.",
                                                                         "errors": ["krok „h”: blok x"]})
    res = client.post("/api/taklab/vision/lab/templates", json={"name": "z", "definition": {}})
    assert res.status_code == 400 and res.json["error"] == "Szablon odrzucony."
    assert res.json["errors"] == ["krok „h”: blok x"]


def test_status_reports_lab(client, vision_env, as_viewer):
    fake, _ = vision_env
    as_viewer["name"] = "admin"
    fake.routes[("GET", "/v1/env/lab/templates")] = FakeResponse(200, {"templates": []})
    assert client.get("/api/taklab/vision/status").json == {"enabled": True, "lab": True, "ocr": False}
    n = len(fake.calls)
    client.get("/api/taklab/vision/status")
    assert len(fake.calls) == n  # wynik z bufora 60 s


def test_status_lab_false_when_service_hides_it(client, vision_env, as_viewer):
    as_viewer["name"] = "admin"
    assert client.get("/api/taklab/vision/status").json == {"enabled": True, "lab": False, "ocr": False}


def test_status_lab_false_when_service_down(client, vision_env, as_viewer):
    fake, _ = vision_env
    as_viewer["name"] = "admin"
    fake.down = True
    assert client.get("/api/taklab/vision/status").json == {"enabled": True, "lab": False, "ocr": False}
