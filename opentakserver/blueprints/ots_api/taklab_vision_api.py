"""taklab: /api/taklab/vision - video analysis on demand (administrator only).

Who is asking: the same viewer as the recordings registry (Flask-Security
session or token, or a client certificate forwarded by marti-tls). Every route
except the signed file route is for the administrator role only; other accounts
get 403, anonymous callers 401, and a server without the vision service
configured answers 404 (/status answers 200 with enabled=false so the menu can
ask without error handling).

Contract: the routes forward to the taklab-vision service (/v1/env/*, see
opentakserver/taklab_vision.py). A service error 4xx passes through with its
status and {"error": message}; an unreachable service is 503.

Signed file route: GET /api/taklab/vision/recordings/<id>/file?expires=&signature=
is called by the vision worker without a session. The HMAC signature binds one
recording and one expiry; it is the only credential. Only ready, not deleted
video recordings are served, with Range support (PyAV seeks over HTTPS).
The token, the signature and signed URLs are never logged.
"""

import time
from datetime import timezone
from urllib.parse import quote, unquote

from flask import Blueprint, Response, request, send_file

from opentakserver import taklab_recordings as rec_core
from opentakserver import taklab_vision as vision
from opentakserver.blueprints.ots_api.taklab_recordings_api import _error, _reply, _viewer
from opentakserver.extensions import db, logger
from opentakserver.models.TaklabRecording import STATE_READY, TaklabRecording

taklab_vision_api = Blueprint("taklab_vision_api", __name__)

MSG_AUTH = "Wymagane logowanie."
MSG_ADMIN = "Analiza wideo jest dostępna tylko dla administratora."
MSG_OFF = "Analiza wideo nie jest włączona na tym serwerze."
MSG_DOWN = "Usługa analizy wideo nie odpowiada."
MSG_NO_RECORDING = "Nie ma takiego nagrania."
MSG_NO_HOST = "Serwer nie ma publicznego adresu, więc nagrań nie da się analizować."
MSG_BAD_BODY = "Wybierz transmisję albo nagranie."
MSG_SIGNATURE = "Podpis adresu jest nieprawidłowy albo wygasł."
MAX_SOURCES = 100
MAX_OVERLAY_DELAY_S = 10.0
SERVICE_PREFIX = "/v1/env/analyses/"
OTS_PREFIX = "/api/taklab/vision/analyses/"
SERVICE_ROOT = "/v1/env/"
OTS_ROOT = "/api/taklab/vision/"
MAX_PHOTO_BYTES = 5 * 1024 * 1024
MSG_TOO_LARGE = "Zdjęcie jest za duże (najwyżej 5 MB)."
MSG_BAD_AFTER = "Parametr after musi być liczbą."
MSG_BAD_ANALYSIS = "Parametr analysis musi być liczbą."
MSG_BAD_LAB_SOURCE = "Wybierz transmisję albo nagranie."
MSG_BAD_NUMBER = "Parametry muszą być liczbami."
LAB_STATUS_TTL_S = 60.0
_LAB_STATUS: dict = {}  # "value" -> (monotonic, bool): czy usługa ma laboratorium dla tego środowiska


def _setup():
    cfg = vision.settings()
    if cfg is None:
        return None, None, _error(MSG_OFF, 404)
    viewer = _viewer()
    if viewer is None:
        return None, None, _error(MSG_AUTH, 401)
    if not rec_core.is_admin(viewer):
        return None, None, _error(MSG_ADMIN, 403)
    return cfg, viewer, None


def _service(cfg, method, path, body=None, data=None, headers=None):
    """(response, None) or (None, error reply)."""
    try:
        return vision.call(cfg, method, path, json_body=body, data=data, headers=headers), None
    except vision.VisionUnavailable:
        return None, _error(MSG_DOWN, 503)


def _pass_json(response):
    if response.status_code >= 500:
        return _error(MSG_DOWN, 503)
    try:
        data = response.json()
    except ValueError:
        data = None
    if response.status_code >= 400:
        message = data.get("error") if isinstance(data, dict) else None
        return _error(message if isinstance(message, str) and message else MSG_DOWN, response.status_code)
    return _reply(data if data is not None else {}, response.status_code)


def _ready_video(rec_id):
    """(recording, path) of a ready, not deleted video with a file on disk, else (None, None)."""
    config = rec_core.settings()
    if config is None or not rec_id or len(rec_id) > 36:
        return None, None
    rec = db.session.get(TaklabRecording, rec_id)
    if rec is None or rec.deleted or rec.kind != "video" or rec.state != STATE_READY:
        return None, None
    path = rec_core.absolute(config, rec.file_path)
    if path is None or not path.is_file():
        return None, None
    return rec, path


def _own_urls(data):
    """Adresy zdjęć z odpowiedzi usługi (/v1/env/...) zamienia na adresy tras OTS."""
    items = data.get("items") if isinstance(data, dict) else None
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        for key, url in list(item.items()):
            if key.endswith("_url") and isinstance(url, str) and url.startswith(SERVICE_ROOT):
                item[key] = OTS_ROOT + url[len(SERVICE_ROOT):]
    return data


def _pass_listing(response):
    """Odpowiedź JSON z listą elementów, których adresy zdjęć wskazują na OTS."""
    if response.status_code >= 400:
        return _pass_json(response)
    try:
        data = _own_urls(response.json())
    except ValueError:
        return _error(MSG_DOWN, 503)
    return _reply(data, response.status_code)


def _pass_entry(response):
    """Jeden wpis listy szukanych (adres miniatury wskazuje na OTS)."""
    if response.status_code >= 400:
        return _pass_json(response)
    try:
        data = response.json()
    except ValueError:
        return _error(MSG_DOWN, 503)
    _own_urls({"items": [data]})
    return _reply(data, response.status_code)


@taklab_vision_api.route("/api/taklab/vision/status", methods=["GET"])
def vision_status():
    cfg = vision.settings()
    if cfg is None:
        return _reply({"enabled": False})
    viewer = _viewer()
    if viewer is None:
        return _error(MSG_AUTH, 401)
    if not rec_core.is_admin(viewer):
        return _error(MSG_ADMIN, 403)
    return _reply({"enabled": True, "lab": _lab_enabled(cfg), "ocr": _ocr().ocr_settings() is not None})


def _lab_enabled(cfg):
    """Czy usługa wystawia laboratorium wizji temu środowisku; wynik trzymany LAB_STATUS_TTL_S sekund."""
    now = time.monotonic()
    cached = _LAB_STATUS.get("value")
    if cached is not None and now - cached[0] < LAB_STATUS_TTL_S:
        return cached[1]
    try:
        response = vision.call(cfg, "GET", "/v1/env/lab/templates")
        value = response.status_code == 200
    except vision.VisionUnavailable:
        value = False
    _LAB_STATUS["value"] = (now, value)
    return value


@taklab_vision_api.route("/api/taklab/vision/sources", methods=["GET"])
def vision_sources():
    cfg, viewer, refusal = _setup()
    if refusal:
        return refusal
    response, failure = _service(cfg, "GET", "/v1/env/streams")
    if failure:
        return failure
    if response.status_code != 200:
        return _pass_json(response)
    try:
        live = response.json().get("streams", [])
    except (ValueError, AttributeError):
        return _error(MSG_DOWN, 503)

    recordings = []
    config = rec_core.settings()
    if config is not None:
        rows = (
            db.session.query(TaklabRecording)
            .filter(
                TaklabRecording.kind == "video",
                TaklabRecording.state == STATE_READY,
                TaklabRecording.deleted.is_(False),
            )
            .order_by(TaklabRecording.started_at.desc(), TaklabRecording.id)
            .limit(MAX_SOURCES * 3)
            .all()
        )
        for rec in rows:
            path = rec_core.absolute(config, rec.file_path)
            if path is None or not path.is_file():
                continue
            recordings.append(
                {
                    "id": rec.id,
                    "name": rec.name or rec_core.default_name(rec, config),
                    "account": rec.account,
                    "started_at": rec.started_at.replace(tzinfo=timezone.utc).isoformat(),
                    "duration_s": rec.duration_s(),
                }
            )
            if len(recordings) >= MAX_SOURCES:
                break
    return _reply({"live": live, "recordings": recordings})


@taklab_vision_api.route("/api/taklab/vision/analyses", methods=["GET"])
def list_analyses():
    cfg, viewer, refusal = _setup()
    if refusal:
        return refusal
    response, failure = _service(cfg, "GET", "/v1/env/analyses")
    return failure or _pass_json(response)


@taklab_vision_api.route("/api/taklab/vision/analyses", methods=["POST"])
def start_analysis():
    cfg, viewer, refusal = _setup()
    if refusal:
        return refusal
    body = request.get_json(silent=True)
    body = body if isinstance(body, dict) else {}
    source = body.get("source")
    if source == "live":
        path = body.get("path")
        if not isinstance(path, str) or not path.strip():
            return _error(MSG_BAD_BODY, 400)
        payload = {"source": "live", "path": path, "created_by": viewer.username}
    elif source == "recording":
        rec_id = body.get("recording_id")
        rec, _path = _ready_video(rec_id if isinstance(rec_id, str) else None)
        if rec is None:
            return _error(MSG_NO_RECORDING, 404)
        if not cfg.host:
            return _error(MSG_NO_HOST, 409)
        config = rec_core.settings()
        payload = {
            "source": "recording",
            "recording_id": rec.id,
            "label": rec.name or rec_core.default_name(rec, config),
            "account": rec.account,
            "started_at": rec.started_at.replace(tzinfo=timezone.utc).timestamp(),
            "duration_s": rec.duration_s(),
            "url": vision.signed_file_url(cfg, rec.id, time.time()),
            "created_by": viewer.username,
        }
    else:
        return _error(MSG_BAD_BODY, 400)
    for key in ("template", "params"):
        if key in body:
            payload[key] = body[key]
    response, failure = _service(cfg, "POST", "/v1/env/analyses", payload)
    if failure:
        return failure
    if response.status_code < 400:
        try:
            number = response.json().get("id")
        except (ValueError, AttributeError):
            number = None
        logger.info(f"taklab vision: {viewer.username} started analysis {number}")
    return _pass_json(response)


@taklab_vision_api.route("/api/taklab/vision/analyses/<int:analysis_id>", methods=["GET"])
def one_analysis(analysis_id):
    cfg, viewer, refusal = _setup()
    if refusal:
        return refusal
    response, failure = _service(cfg, "GET", f"/v1/env/analyses/{analysis_id}")
    return failure or _pass_json(response)


@taklab_vision_api.route("/api/taklab/vision/analyses/<int:analysis_id>/stop", methods=["POST"])
def stop_analysis(analysis_id):
    cfg, viewer, refusal = _setup()
    if refusal:
        return refusal
    response, failure = _service(cfg, "POST", f"/v1/env/analyses/{analysis_id}/stop")
    if failure:
        return failure
    if response.status_code < 400:
        logger.info(f"taklab vision: {viewer.username} stopped analysis {analysis_id}")
    return _pass_json(response)


@taklab_vision_api.route("/api/taklab/vision/analyses/<int:analysis_id>/faces", methods=["GET"])
def analysis_faces(analysis_id):
    cfg, viewer, refusal = _setup()
    if refusal:
        return refusal
    response, failure = _service(cfg, "GET", f"/v1/env/analyses/{analysis_id}/faces")
    if failure:
        return failure
    if response.status_code != 200:
        return _pass_json(response)
    try:
        data = response.json()
        for item in data.get("items", []):
            url = item.get("thumb_url")
            if isinstance(url, str) and url.startswith(SERVICE_PREFIX):
                item["thumb_url"] = OTS_PREFIX + url[len(SERVICE_PREFIX):]
    except (ValueError, AttributeError):
        return _error(MSG_DOWN, 503)
    return _reply(data)


@taklab_vision_api.route("/api/taklab/vision/analyses/<int:analysis_id>/plates", methods=["GET"])
def analysis_plates(analysis_id):
    cfg, viewer, refusal = _setup()
    if refusal:
        return refusal
    response, failure = _service(cfg, "GET", f"/v1/env/analyses/{analysis_id}/plates")
    return failure or _pass_listing(response)


@taklab_vision_api.route(
    "/api/taklab/vision/analyses/<int:analysis_id>/persons/<int:person_id>/thumb.jpg", methods=["GET"]
)
def person_thumb(analysis_id, person_id):
    cfg, viewer, refusal = _setup()
    if refusal:
        return refusal
    response, failure = _service(
        cfg, "GET", f"/v1/env/analyses/{analysis_id}/persons/{person_id}/thumb.jpg"
    )
    if failure:
        return failure
    if response.status_code != 200:
        return _pass_json(response)
    result = Response(response.content, mimetype="image/jpeg")
    result.headers["Cache-Control"] = "private, no-store"
    return result


def _jpeg_from(response):
    if response.status_code != 200:
        return _pass_json(response)
    result = Response(response.content, mimetype="image/jpeg")
    result.headers["Cache-Control"] = "private, no-store"
    return result


@taklab_vision_api.route("/api/taklab/vision/analyses/<int:analysis_id>/overlay", methods=["GET"])
def analysis_overlay(analysis_id):
    """Ramki osób w analizowanej transmisji i kto to jest (nakładka odtwarzacza)."""
    cfg, viewer, refusal = _setup()
    if refusal:
        return refusal
    try:
        delay = float(request.args.get("delay", "0"))
    except ValueError:
        delay = 0.0
    if not delay == delay or delay < 0 or delay > MAX_OVERLAY_DELAY_S:  # NaN albo poza zakresem
        delay = 0.0
    response, failure = _service(cfg, "GET", f"/v1/env/analyses/{analysis_id}/overlay?delay={delay:.2f}")
    return failure or _pass_json(response)


@taklab_vision_api.route(
    "/api/taklab/vision/sightings/<int:sighting_id>/<any(face, frame):image>.jpg", methods=["GET"]
)
def sighting_image(sighting_id, image):
    """Wycinek twarzy albo cała klatka jednego widzenia (link do poprzedniego rozpoznania)."""
    cfg, viewer, refusal = _setup()
    if refusal:
        return refusal
    response, failure = _service(cfg, "GET", f"/v1/env/sightings/{sighting_id}/{image}.jpg")
    return failure or _jpeg_from(response)


@taklab_vision_api.route("/api/taklab/vision/templates", methods=["GET"])
def templates():
    cfg, viewer, refusal = _setup()
    if refusal:
        return refusal
    response, failure = _service(cfg, "GET", "/v1/env/templates")
    return failure or _pass_json(response)


@taklab_vision_api.route("/api/taklab/vision/analyses/<int:analysis_id>/objects", methods=["GET"])
def analysis_objects(analysis_id):
    cfg, viewer, refusal = _setup()
    if refusal:
        return refusal
    response, failure = _service(cfg, "GET", f"/v1/env/analyses/{analysis_id}/objects")
    return failure or _pass_listing(response)


@taklab_vision_api.route("/api/taklab/vision/analyses/<int:analysis_id>/counts", methods=["GET"])
def analysis_counts(analysis_id):
    cfg, viewer, refusal = _setup()
    if refusal:
        return refusal
    response, failure = _service(cfg, "GET", f"/v1/env/analyses/{analysis_id}/counts")
    return failure or _pass_json(response)


@taklab_vision_api.route("/api/taklab/vision/analyses/<int:analysis_id>/motions", methods=["GET"])
def analysis_motions(analysis_id):
    cfg, viewer, refusal = _setup()
    if refusal:
        return refusal
    response, failure = _service(cfg, "GET", f"/v1/env/analyses/{analysis_id}/motions")
    return failure or _pass_listing(response)


@taklab_vision_api.route("/api/taklab/vision/objects/<int:object_id>/<any(crop, frame):image>.jpg", methods=["GET"])
def object_image(object_id, image):
    cfg, viewer, refusal = _setup()
    if refusal:
        return refusal
    response, failure = _service(cfg, "GET", f"/v1/env/objects/{object_id}/{image}.jpg")
    return failure or _jpeg_from(response)


@taklab_vision_api.route("/api/taklab/vision/motions/<int:motion_id>/frame.jpg", methods=["GET"])
def motion_frame(motion_id):
    cfg, viewer, refusal = _setup()
    if refusal:
        return refusal
    response, failure = _service(cfg, "GET", f"/v1/env/motions/{motion_id}/frame.jpg")
    return failure or _jpeg_from(response)


@taklab_vision_api.route("/api/taklab/vision/watchlist", methods=["GET"])
def watchlist_list():
    cfg, viewer, refusal = _setup()
    if refusal:
        return refusal
    response, failure = _service(cfg, "GET", "/v1/env/watchlist")
    return failure or _pass_listing(response)


@taklab_vision_api.route("/api/taklab/vision/watchlist", methods=["POST"])
def watchlist_add():
    cfg, viewer, refusal = _setup()
    if refusal:
        return refusal
    body = request.get_json(silent=True)
    payload = dict(body) if isinstance(body, dict) else {}
    payload["created_by"] = viewer.username  # zawsze konto z OTS, nigdy z klienta
    response, failure = _service(cfg, "POST", "/v1/env/watchlist", payload)
    return failure or _pass_entry(response)


@taklab_vision_api.route("/api/taklab/vision/watchlist/photo", methods=["POST"])
def watchlist_photo():
    cfg, viewer, refusal = _setup()
    if refusal:
        return refusal
    if request.content_length is not None and request.content_length > MAX_PHOTO_BYTES:
        return _error(MSG_TOO_LARGE, 413)
    raw = request.stream.read(MAX_PHOTO_BYTES + 1)  # nagłówek może kłamać albo go brakować
    if len(raw) > MAX_PHOTO_BYTES:
        return _error(MSG_TOO_LARGE, 413)
    headers = {
        "X-Label": request.headers.get("X-Label", ""),
        "X-Created-By": quote(viewer.username, safe=""),
    }
    if request.headers.get("Content-Type"):
        headers["Content-Type"] = request.headers["Content-Type"]
    response, failure = _service(cfg, "POST", "/v1/env/watchlist/photo", data=raw, headers=headers)
    return failure or _pass_entry(response)


@taklab_vision_api.route("/api/taklab/vision/watchlist/<int:entry_id>", methods=["PATCH"])
def watchlist_patch(entry_id):
    cfg, viewer, refusal = _setup()
    if refusal:
        return refusal
    body = request.get_json(silent=True)
    response, failure = _service(
        cfg, "PATCH", f"/v1/env/watchlist/{entry_id}", body if isinstance(body, dict) else {}
    )
    return failure or _pass_entry(response)


@taklab_vision_api.route("/api/taklab/vision/watchlist/<int:entry_id>", methods=["DELETE"])
def watchlist_delete(entry_id):
    cfg, viewer, refusal = _setup()
    if refusal:
        return refusal
    response, failure = _service(cfg, "DELETE", f"/v1/env/watchlist/{entry_id}")
    if failure:
        return failure
    if response.status_code == 204:
        logger.info(f"taklab vision: {viewer.username} removed watchlist entry {entry_id}")
        empty = Response(status=204)
        empty.headers["Cache-Control"] = "no-store"
        return empty
    return _pass_json(response)


@taklab_vision_api.route("/api/taklab/vision/watchlist/<int:entry_id>/thumb.jpg", methods=["GET"])
def watchlist_thumb(entry_id):
    cfg, viewer, refusal = _setup()
    if refusal:
        return refusal
    response, failure = _service(cfg, "GET", f"/v1/env/watchlist/{entry_id}/thumb.jpg")
    return failure or _jpeg_from(response)


@taklab_vision_api.route("/api/taklab/vision/alerts", methods=["GET"])
def alerts():
    cfg, viewer, refusal = _setup()
    if refusal:
        return refusal
    query = []
    for name, message in (("after", MSG_BAD_AFTER), ("analysis", MSG_BAD_ANALYSIS)):
        value = request.args.get(name)
        if value is not None:
            try:
                query.append(f"{name}={int(value)}")
            except ValueError:
                return _error(message, 400)
    path = "/v1/env/alerts" + ("?" + "&".join(query) if query else "")
    response, failure = _service(cfg, "GET", path)
    return failure or _pass_json(response)


@taklab_vision_api.route("/api/taklab/vision/recordings/<rec_id>/file", methods=["GET"])
def signed_recording_file(rec_id):
    cfg = vision.settings()
    if cfg is None:
        return _error(MSG_OFF, 404)
    rec_id = unquote(rec_id)
    if not vision.signature_valid(
        cfg, rec_id, request.args.get("expires"), request.args.get("signature"), time.time()
    ):
        return _error(MSG_SIGNATURE, 403)
    rec, path = _ready_video(rec_id)
    if rec is None:
        return _error(MSG_NO_RECORDING, 404)
    response = send_file(
        path, mimetype=rec.mime or "video/mp4", conditional=True, max_age=0
    )
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Accel-Buffering"] = "no"
    return response


# -- laboratorium wizji (spec 2026-11-29-vision-lab) -------------------------------------------
# Trasy 1:1 do /v1/env/lab/* usługi, tylko dla administratora. OTS sam wpisuje autora
# (created_by) i dla nagrania buduje źródło z podpisanym adresem pliku, jak przy analizie.

def _lab_forward(method, path, body=None):
    cfg, viewer, refusal = _setup()
    if refusal:
        return refusal
    response, failure = _service(cfg, method, path, body)
    return failure or _pass_json(response)


def _int_args(*names):
    """Liczby całkowite z zapytania (pomija brakujące); None, gdy któraś nie jest liczbą."""
    out = {}
    for name in names:
        value = request.args.get(name)
        if value is None:
            continue
        try:
            out[name] = int(value)
        except ValueError:
            return None
    return out


@taklab_vision_api.route("/api/taklab/vision/lab/templates", methods=["GET"])
def lab_templates():
    return _lab_forward("GET", "/v1/env/lab/templates")


@taklab_vision_api.route("/api/taklab/vision/lab/templates", methods=["POST"])
def lab_template_add():
    cfg, viewer, refusal = _setup()
    if refusal:
        return refusal
    body = request.get_json(silent=True)
    body = body if isinstance(body, dict) else {}
    payload = {"name": body.get("name"), "description": body.get("description") or "",
               "definition": body.get("definition"), "params_schema": body.get("params_schema") or {},
               "created_by": viewer.username}
    response, failure = _service(cfg, "POST", "/v1/env/lab/templates", payload)
    if failure:
        return failure
    if response.status_code < 400:
        logger.info(f"taklab vision lab: {viewer.username} added a template")
    return _pass_lab(response)


@taklab_vision_api.route("/api/taklab/vision/lab/templates/<int:template_id>", methods=["PATCH"])
def lab_template_update(template_id):
    cfg, viewer, refusal = _setup()
    if refusal:
        return refusal
    body = request.get_json(silent=True)
    body = {k: v for k, v in (body if isinstance(body, dict) else {}).items()
            if k in ("name", "description", "definition", "params_schema")}
    response, failure = _service(cfg, "PATCH", f"/v1/env/lab/templates/{template_id}", body)
    return failure or _pass_lab(response)


@taklab_vision_api.route("/api/taklab/vision/lab/templates/<int:template_id>", methods=["DELETE"])
def lab_template_delete(template_id):
    return _lab_forward("DELETE", f"/v1/env/lab/templates/{template_id}")


@taklab_vision_api.route("/api/taklab/vision/lab/runs", methods=["GET"])
def lab_runs():
    return _lab_forward("GET", "/v1/env/lab/runs")


@taklab_vision_api.route("/api/taklab/vision/lab/runs", methods=["POST"])
def lab_run_start():
    cfg, viewer, refusal = _setup()
    if refusal:
        return refusal
    body = request.get_json(silent=True)
    body = body if isinstance(body, dict) else {}
    source = body.get("source")
    kind = source.get("kind") if isinstance(source, dict) else None
    if kind == "live":
        path = source.get("path")
        if not isinstance(path, str) or not path.strip():
            return _error(MSG_BAD_LAB_SOURCE, 400)
        service_source = {"kind": "live", "path": path}
    elif kind == "recording":
        rec_id = source.get("recording_id")
        rec, _path = _ready_video(rec_id if isinstance(rec_id, str) else None)
        if rec is None:
            return _error(MSG_NO_RECORDING, 404)
        if not cfg.host:
            return _error(MSG_NO_HOST, 409)
        service_source = {"kind": "recording", "recording_id": rec.id,
                          "label": rec.name or rec_core.default_name(rec, rec_core.settings()),
                          "duration_s": rec.duration_s(), "url": vision.signed_file_url(cfg, rec.id, time.time())}
    else:
        return _error(MSG_BAD_LAB_SOURCE, 400)
    payload = {"source": service_source, "a": body.get("a"), "b": body.get("b"), "created_by": viewer.username}
    if "duration_s" in body:
        payload["duration_s"] = body["duration_s"]
    response, failure = _service(cfg, "POST", "/v1/env/lab/runs", payload)
    if failure:
        return failure
    if response.status_code < 400:
        logger.info(f"taklab vision lab: {viewer.username} started a run")
    return _pass_lab(response)


@taklab_vision_api.route("/api/taklab/vision/lab/runs/<int:run_id>", methods=["GET"])
def lab_run(run_id):
    return _lab_forward("GET", f"/v1/env/lab/runs/{run_id}")


@taklab_vision_api.route("/api/taklab/vision/lab/runs/<int:run_id>/stop", methods=["POST"])
def lab_run_stop(run_id):
    return _lab_forward("POST", f"/v1/env/lab/runs/{run_id}/stop")


@taklab_vision_api.route("/api/taklab/vision/lab/runs/<int:run_id>/frames", methods=["GET"])
def lab_run_frames(run_id):
    args = _int_args("from_ms", "to_ms")
    if args is None:
        return _error(MSG_BAD_NUMBER, 400)
    query = "&".join(f"{k}={v}" for k, v in args.items())
    return _lab_forward("GET", f"/v1/env/lab/runs/{run_id}/frames" + (f"?{query}" if query else ""))


@taklab_vision_api.route("/api/taklab/vision/lab/runs/<int:run_id>/live", methods=["GET"])
def lab_run_live(run_id):
    return _lab_forward("GET", f"/v1/env/lab/runs/{run_id}/live")


@taklab_vision_api.route("/api/taklab/vision/lab/compare", methods=["GET"])
def lab_compare():
    args = _int_args("a", "b")
    if args is None or set(args) != {"a", "b"}:
        return _error(MSG_BAD_NUMBER, 400)
    return _lab_forward("GET", f"/v1/env/lab/compare?a={args['a']}&b={args['b']}")


def _pass_lab(response):
    """Jak _pass_json, ale przy 400 przenosi listę błędów walidacji szablonu (`errors`)."""
    if response.status_code == 400:
        try:
            data = response.json()
        except ValueError:
            data = None
        if isinstance(data, dict) and isinstance(data.get("errors"), list):
            return _reply({"error": data.get("error") or MSG_DOWN,
                           "errors": [e for e in data["errors"] if isinstance(e, str)]}, 400)
    return _pass_json(response)


# -- zrzuty klatek laboratorium (spec 2026-12-01-vision-lab-snapshots) ----------------------------
# OTS dopisuje autora i konto źródła (kamera albo nagranie), a odczyt tekstu zleca sam, własnym
# klientem kolejki OCR i bez archiwizacji skanu. Wszystkie zadania OCR ze zrzutów należą do jednego
# konta kolejki, żeby stan sprawdzał każdy administrator środowiska.
OCR_LAB_ACCOUNT = "lab:snapshots"
MSG_OCR_OFF = "OCR niedostępny."
MSG_OCR_GONE = "Zadanie OCR wygasło. Uruchom odczyt jeszcze raz."
SNAPSHOT_SOURCE_FIELDS = ("kind", "path", "recording_id", "t_ms", "label")


def _ocr():
    # moduł, nie blueprint o tej samej nazwie z __init__ pakietu marti_api
    import importlib  # noqa: PLC0415
    return importlib.import_module("opentakserver.blueprints.marti_api.taklab_ocr_marti_api")


def _snapshot_account(cfg, source):
    """Konto kamery (transmisja) albo nagrania; None, gdy nieznane."""
    if not isinstance(source, dict):
        return None
    if source.get("kind") == "recording":
        rec_id = source.get("recording_id")
        if not isinstance(rec_id, str) or not 0 < len(rec_id) <= 36:
            return None
        rec = db.session.get(TaklabRecording, rec_id)
        return rec.account if rec is not None else None
    path = source.get("path")
    response, failure = _service(cfg, "GET", "/v1/env/streams")
    if failure or response.status_code != 200:
        return None
    try:
        streams = response.json().get("streams", [])
    except (ValueError, AttributeError):
        return None
    return next((s.get("account") for s in streams if isinstance(s, dict) and s.get("path") == path), None)


@taklab_vision_api.route("/api/taklab/vision/lab/snapshots", methods=["GET"])
def lab_snapshots():
    return _lab_forward("GET", "/v1/env/lab/snapshots")


@taklab_vision_api.route("/api/taklab/vision/lab/snapshots", methods=["POST"])
def lab_snapshot_add():
    cfg, viewer, refusal = _setup()
    if refusal:
        return refusal
    body = request.get_json(silent=True)
    body = body if isinstance(body, dict) else {}
    source = body.get("source")
    source = {k: v for k, v in source.items() if k in SNAPSHOT_SOURCE_FIELDS} if isinstance(source, dict) else None
    payload = {"jpeg_b64": body.get("jpeg_b64"), "source": source, "captured_at": body.get("captured_at"),
               "source_account": _snapshot_account(cfg, source), "created_by": viewer.username}
    response, failure = _service(cfg, "POST", "/v1/env/lab/snapshots", payload)
    if failure:
        return failure
    if response.status_code < 400:
        logger.info(f"taklab vision lab: {viewer.username} took a snapshot")
    return _pass_json(response)


def _patch_ocr(cfg, snapshot_id, fields):
    response, failure = _service(cfg, "PATCH", f"/v1/env/lab/snapshots/{snapshot_id}/ocr", fields)
    return failure or _pass_json(response)


def _finish_ocr(cfg, snapshot_id, view):
    """Gdy odczyt czeka, pyta kolejkę i wpisuje wynik do usługi; zwraca odpowiedź albo None (bez zmian)."""
    ocr_view = view.get("ocr") if isinstance(view, dict) else None
    if not isinstance(ocr_view, dict) or ocr_view.get("state") != "pending" or not ocr_view.get("job"):
        return None
    ocr = _ocr()
    settings = ocr.ocr_settings()
    if settings is None:
        return _patch_ocr(cfg, snapshot_id, {"state": "failed", "error": MSG_OCR_OFF})
    try:
        job = ocr.job_status(settings, OCR_LAB_ACCOUNT, ocr_view["job"])
    except ocr.OcrJobGone:
        return _patch_ocr(cfg, snapshot_id, {"state": "failed", "error": MSG_OCR_GONE})
    except ocr.OcrUnavailable:
        return None
    if job.get("status") == "done":
        text = job.get("text") if isinstance(job.get("text"), str) else ""
        return _patch_ocr(cfg, snapshot_id, {"state": "done", "text": text})
    if job.get("status") in ("error", "cancelled"):
        error = job.get("error") if isinstance(job.get("error"), str) else MSG_OCR_GONE
        return _patch_ocr(cfg, snapshot_id, {"state": "failed", "error": error})
    return None


def _snapshot_view(cfg, snapshot_id):
    """(view, response) zrzutu z usługi; view None, gdy odpowiedź to błąd."""
    response, failure = _service(cfg, "GET", f"/v1/env/lab/snapshots/{snapshot_id}")
    if failure:
        return None, failure
    if response.status_code != 200:
        return None, _pass_json(response)
    try:
        return response.json(), None
    except ValueError:
        return None, _error(MSG_DOWN, 503)


@taklab_vision_api.route("/api/taklab/vision/lab/snapshots/<int:snapshot_id>", methods=["GET"])
def lab_snapshot(snapshot_id):
    cfg, viewer, refusal = _setup()
    if refusal:
        return refusal
    view, failure = _snapshot_view(cfg, snapshot_id)
    if failure:
        return failure
    return _finish_ocr(cfg, snapshot_id, view) or _reply(view)


@taklab_vision_api.route("/api/taklab/vision/lab/snapshots/<int:snapshot_id>", methods=["DELETE"])
def lab_snapshot_delete(snapshot_id):
    cfg, viewer, refusal = _setup()
    if refusal:
        return refusal
    response, failure = _service(cfg, "DELETE", f"/v1/env/lab/snapshots/{snapshot_id}")
    if failure:
        return failure
    if response.status_code == 204:
        return Response(status=204)
    return _pass_json(response)


@taklab_vision_api.route("/api/taklab/vision/lab/snapshots/<int:snapshot_id>/image.jpg", methods=["GET"])
def lab_snapshot_image(snapshot_id):
    cfg, viewer, refusal = _setup()
    if refusal:
        return refusal
    response, failure = _service(cfg, "GET", f"/v1/env/lab/snapshots/{snapshot_id}/image.jpg")
    return failure or _jpeg_from(response)


@taklab_vision_api.route("/api/taklab/vision/lab/snapshots/<int:snapshot_id>/faces/<int:index>.jpg",
                         methods=["GET"])
def lab_snapshot_face(snapshot_id, index):
    cfg, viewer, refusal = _setup()
    if refusal:
        return refusal
    response, failure = _service(cfg, "GET", f"/v1/env/lab/snapshots/{snapshot_id}/faces/{index}.jpg")
    return failure or _jpeg_from(response)


@taklab_vision_api.route("/api/taklab/vision/lab/snapshots/<int:snapshot_id>/watch", methods=["POST"])
def lab_snapshot_watch(snapshot_id):
    cfg, viewer, refusal = _setup()
    if refusal:
        return refusal
    body = request.get_json(silent=True)
    body = {k: v for k, v in (body if isinstance(body, dict) else {}).items() if k in ("kind", "index", "label", "plate")}
    response, failure = _service(cfg, "POST", f"/v1/env/lab/snapshots/{snapshot_id}/watch",
                                 body | {"created_by": viewer.username})
    if failure:
        return failure
    if response.status_code < 400:
        logger.info(f"taklab vision lab: {viewer.username} added a snapshot item to the watch list")
    return _pass_json(response)


@taklab_vision_api.route("/api/taklab/vision/lab/snapshots/<int:snapshot_id>/ocr", methods=["POST"])
def lab_snapshot_ocr(snapshot_id):
    cfg, viewer, refusal = _setup()
    if refusal:
        return refusal
    ocr = _ocr()
    settings = ocr.ocr_settings()
    if settings is None:
        return _error(MSG_OCR_OFF, 409)
    view, failure = _snapshot_view(cfg, snapshot_id)
    if failure:
        return failure
    ocr_view = view.get("ocr") if isinstance(view, dict) else None
    if isinstance(ocr_view, dict) and ocr_view.get("state") == "pending":
        return _finish_ocr(cfg, snapshot_id, view) or _reply(view)  # odczyt już trwa: bez drugiego zadania
    # zajęcie w usłudze przed zleceniem: z dwóch kliknięć naraz zleca tylko to, które wygra
    claim, failure = _service(cfg, "PATCH", f"/v1/env/lab/snapshots/{snapshot_id}/ocr",
                              {"state": "pending", "claim": True})
    if failure:
        return failure
    if claim.status_code == 409:
        try:
            current = claim.json()
        except ValueError:
            current = None
        if isinstance(current, dict):
            current.pop("error", None)
            return _reply(current)
        return _pass_json(claim)
    if claim.status_code != 200:
        return _pass_json(claim)
    response, failure = _service(cfg, "GET", f"/v1/env/lab/snapshots/{snapshot_id}/image.jpg")
    if failure or response.status_code != 200:
        _patch_ocr(cfg, snapshot_id, {"state": "failed", "error": MSG_DOWN})
        return failure or _pass_json(response)
    try:
        job = ocr.submit_image(settings, OCR_LAB_ACCOUNT, response.content, "image/jpeg", archive=False)
    except ocr.OcrRefused as e:
        _patch_ocr(cfg, snapshot_id, {"state": "failed", "error": e.message})
        return _error(e.message, e.status)
    except ocr.OcrUnavailable:
        _patch_ocr(cfg, snapshot_id, {"state": "failed", "error": ocr.MSG_UNAVAILABLE})
        return _error(ocr.MSG_UNAVAILABLE, 503)
    logger.info(f"taklab vision lab: {viewer.username} asked for OCR of a snapshot")
    return _patch_ocr(cfg, snapshot_id, {"state": "pending", "job": job})
