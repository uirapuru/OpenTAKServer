"""Voice recordings history for the TakLab plugins (ATAK/TAKX).

/Marti/api/taklab/voice/recordings...: the plugin lists a channel's
recordings with transcripts and fetches the audio with the phone's client
certificate (marti-tls passes it in X-Ssl-Cert). OTS checks the account and
the access rule, then forwards the call to the voice registry of this
environment with the environment's token in x-voice-token and the account in
x-voice-user. The registry token never leaves the cluster.

Access rule: the account sees the history when the allow list
(OTS_TAKLAB_VOICE_HISTORY_USERS) holds "*" or the account and the block list
(OTS_TAKLAB_VOICE_HISTORY_BLOCKED) does not hold it. Comparison is
case-insensitive, after stripping spaces. An empty allow list means nobody.

Settings come only from the environment (the Helm chart), never from
config.yml. Neither tokens nor request bodies are written to the log.
"""

import os

import requests
from cryptography.x509.oid import NameOID
from flask import Blueprint, Response, jsonify, request, stream_with_context
from flask import current_app as app

from opentakserver.blueprints.marti_api.marti_api import verify_client_cert
from opentakserver.extensions import logger

taklab_voice_marti_api = Blueprint("taklab_voice_marti_api", __name__)

# Read timeout below the 30 s proxy_read_timeout of marti-tls, so the phone
# gets our 503 with a Polish message instead of nginx's bare 504.
FORWARD_TIMEOUT = (5, 25)
DEFAULT_LIMIT = 50
MAX_LIMIT = 200
ITEM_FIELDS = ("id", "channel", "author", "started_at", "duration_s", "transcript", "transcript_status")

MSG_CERT = "Wymagany certyfikat klienta."
MSG_ACCOUNT = "Konto nie istnieje albo jest wyłączone."
MSG_FORBIDDEN = "Historia głosu jest wyłączona dla tego konta."
MSG_OFF = "Historia głosówek niedostępna na tym serwerze."
MSG_UNAVAILABLE = "Rejestr głosu jest chwilowo niedostępny. Spróbuj za chwilę."
MSG_BAD_REQUEST = "Nieprawidłowe zapytanie."
MSG_NOT_FOUND = "Nie znaleziono."


def voice_settings() -> dict | None:
    """URL and token of the voice registry, or None when it is not configured."""
    url = (os.environ.get("OTS_TAKLAB_VOICE_URL") or "").strip().rstrip("/")
    token = (os.environ.get("OTS_TAKLAB_VOICE_TOKEN") or "").strip()
    if not (url and token):
        return None
    return {"url": url, "token": token}


def _names(key: str) -> set[str]:
    return {n.strip().lower() for n in (os.environ.get(key) or "").split(",") if n.strip()}


def history_allowed(username: str) -> bool:
    if voice_settings() is None:
        return False
    name = (username or "").strip().lower()
    allowed = _names("OTS_TAKLAB_VOICE_HISTORY_USERS")
    blocked = _names("OTS_TAKLAB_VOICE_HISTORY_BLOCKED")
    return ("*" in allowed or name in allowed) and name not in blocked


def _reply(body, status: int) -> Response:
    response = jsonify(body)
    response.status_code = status
    response.headers["Cache-Control"] = "no-store"
    return response


def _error(message: str, status: int) -> Response:
    return _reply({"error": message}, status)


def _account() -> tuple[str | None, Response | None]:
    cert = verify_client_cert()
    if not cert:
        return None, _error(MSG_CERT, 403)
    names = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
    username = names[0].value if names else None
    if not username:
        return None, _error(MSG_ACCOUNT, 403)
    user = app.security.datastore.find_user(username=username)
    if not user or not user.active:
        return None, _error(MSG_ACCOUNT, 403)
    return username, None


def _prepare() -> tuple[str | None, dict | None, Response | None]:
    """Account (403), settings (404), permission (403) - in this order, so an
    unknown certificate learns nothing about the server's configuration."""
    username, refusal = _account()
    if refusal:
        return None, None, refusal
    settings = voice_settings()
    if settings is None:
        return None, None, _error(MSG_OFF, 404)
    if not history_allowed(username):
        return None, None, _error(MSG_FORBIDDEN, 403)
    return username, settings, None


def _call(path: str, settings: dict, username: str, **kwargs):
    headers = {"x-voice-token": settings["token"], "x-voice-user": username}
    try:
        return requests.request(
            "GET", settings["url"] + path, timeout=FORWARD_TIMEOUT, headers=headers, **kwargs
        )
    except requests.RequestException as e:
        logger.warning("taklab voice registry unreachable: {}".format(type(e).__name__))
        return None


def _int_param(name: str) -> int | None:
    """Integer query parameter; raises ValueError when present but not a number."""
    raw = request.args.get(name)
    return None if raw is None or raw == "" else int(raw)


@taklab_voice_marti_api.route("/Marti/api/taklab/voice/recordings", methods=["GET"])
def list_recordings():
    username, settings, refusal = _prepare()
    if refusal:
        return refusal
    channel = request.args.get("channel", "")
    try:
        before_id = _int_param("before_id")
        limit = _int_param("limit")
    except ValueError:
        return _error(MSG_BAD_REQUEST, 400)
    if not channel.strip() or (before_id is not None and before_id < 0):
        return _error(MSG_BAD_REQUEST, 400)
    params = {"channel": channel, "limit": DEFAULT_LIMIT if limit is None else max(1, min(limit, MAX_LIMIT))}
    if before_id is not None:
        params["before_id"] = before_id

    upstream = _call("/api/v1/recordings", settings, username, params=params)
    if upstream is None:
        return _error(MSG_UNAVAILABLE, 503)
    if upstream.status_code != 200:
        logger.warning("taklab voice registry answered {}".format(upstream.status_code))
        return _error(MSG_UNAVAILABLE, 503)
    try:
        rows = upstream.json()["items"]
        items = [{k: row.get(k) for k in ITEM_FIELDS} for row in rows]
    except (ValueError, KeyError, TypeError, AttributeError):
        return _error(MSG_UNAVAILABLE, 503)
    return _reply({"items": items}, 200)


@taklab_voice_marti_api.route("/Marti/api/taklab/voice/recordings/<int:rid>/audio", methods=["GET"])
def recording_audio(rid):
    username, settings, refusal = _prepare()
    if refusal:
        return refusal
    upstream = _call("/api/v1/recordings/{}/audio".format(rid), settings, username, stream=True)
    if upstream is None:
        return _error(MSG_UNAVAILABLE, 503)
    if upstream.status_code != 200:
        upstream.close()
        if upstream.status_code == 404:
            return _error(MSG_NOT_FOUND, 404)
        logger.warning("taklab voice registry answered {}".format(upstream.status_code))
        return _error(MSG_UNAVAILABLE, 503)

    def chunks():
        try:
            yield from upstream.iter_content(chunk_size=64 * 1024)
        finally:
            upstream.close()

    response = Response(stream_with_context(chunks()), status=200, mimetype="audio/ogg")
    if upstream.headers.get("Content-Length"):
        response.headers["Content-Length"] = upstream.headers["Content-Length"]
    response.headers["Cache-Control"] = "no-store"
    return response
