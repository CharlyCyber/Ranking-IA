"""Servidor HTTP para Dashboard, API pública, healthcheck y webhook de Telegram.

El puerto se abre antes de preparar Playwright para que el hosting detecte el
servicio rápidamente. No hay auto-ping: en Render Free el webhook permite que el
proceso duerma entre actualizaciones sin consumir horas gratuitas.
"""

import logging
import time
from datetime import datetime, timezone

from flask import Flask, current_app, jsonify, redirect, request
from werkzeug.serving import make_server

from src.config import APP_MODE, APP_VERSION, HTTP_PORT, SKIP_CHROMIUM_INSTALL, UPDATE_INTERVAL_MINUTES, WEBHOOK_MODE
from src.db import utc_now_iso
from src.web import db as web_db
from src.web import web
from src.webhook import MAX_BODY_BYTES, WEBHOOK_BRIDGE_KEY, WEBHOOK_PATH

logger = logging.getLogger(__name__)

_WORKER_STATUS_CACHE: dict[str, object] = {"checked_at": 0.0, "active": False, "heartbeat": None}


RUNTIME_STATE: dict[str, object] = {
    "started_at": utc_now_iso(),
    "bot_polling_active": False,
    "webhook_active": False,
    "chromium_ready": SKIP_CHROMIUM_INSTALL,
    "last_heartbeat": None,
    "last_update_check": None,
    "last_update_message": None,
    "last_change": None,
    "last_broadcast_count": 0,
}


def _shared_worker_status() -> tuple[bool, str | None]:
    """Lee el heartbeat compartido por Turso para compatibilidad con un worker separado."""
    if APP_MODE != "web" or not web_db._turso_endpoint:
        return False, None
    now = time.monotonic()
    if now - float(_WORKER_STATUS_CACHE["checked_at"]) < 15:
        return bool(_WORKER_STATUS_CACHE["active"]), _WORKER_STATUS_CACHE["heartbeat"]
    heartbeat = None
    active = False
    try:
        heartbeat = web_db.get_state("bot_heartbeat")
        if heartbeat:
            seen = datetime.fromisoformat(str(heartbeat).replace("Z", "+00:00"))
            if seen.tzinfo is None:
                seen = seen.replace(tzinfo=timezone.utc)
            active = (datetime.now(timezone.utc) - seen).total_seconds() <= 180
    except Exception as exc:  # noqa: BLE001
        logger.warning("No se pudo comprobar el heartbeat compartido: %s", exc)
    _WORKER_STATUS_CACHE.update(checked_at=now, active=active, heartbeat=heartbeat)
    return active, heartbeat


def resolve_http_port() -> int:
    return HTTP_PORT


def create_flask_app() -> Flask:
    app = Flask(__name__)
    app.register_blueprint(web)

    @app.route("/health")
    def health():
        worker_active = bool(RUNTIME_STATE["bot_polling_active"])
        worker_heartbeat = RUNTIME_STATE["last_heartbeat"]
        if not worker_active:
            worker_active, shared_heartbeat = _shared_worker_status()
            worker_heartbeat = shared_heartbeat or worker_heartbeat
        webhook_active = bool(current_app.config.get(WEBHOOK_BRIDGE_KEY))
        payload = {
            "status": "ok",
            "message": "Ranking AI Agent is Alive!",
            "version": APP_VERSION,
            "timestamp": utc_now_iso(),
            "uptime_check": True,
            "update_interval_minutes": UPDATE_INTERVAL_MINUTES,
            "started_at": RUNTIME_STATE["started_at"],
            # Se conservan las claves antiguas para no romper monitores existentes.
            "bot_polling_active": worker_active,
            "webhook_active": webhook_active,
            "bot_active": worker_active or webhook_active,
            "chromium_ready": RUNTIME_STATE["chromium_ready"],
            "last_heartbeat": worker_heartbeat,
            "last_update_check": RUNTIME_STATE["last_update_check"],
            "last_update_message": RUNTIME_STATE["last_update_message"],
            "last_change": RUNTIME_STATE["last_change"],
            "last_broadcast_count": RUNTIME_STATE["last_broadcast_count"],
        }
        # En modo webhook, un healthcheck no debe anunciar disponibilidad antes de
        # registrar el webhook. En local/polling se mantiene el comportamiento anterior.
        if WEBHOOK_MODE and APP_MODE != "web" and not webhook_active:
            return jsonify(payload), 503
        return jsonify(payload)

    @app.route(WEBHOOK_PATH, methods=["POST"])
    def telegram_webhook():
        """Recibe updates de Telegram y los entrega al bucle asyncio del bot."""
        length = request.content_length
        if length is not None and (length < 0 or length > MAX_BODY_BYTES):
            return "", 413, {"Content-Type": "text/plain; charset=utf-8"}
        bridge = current_app.config.get(WEBHOOK_BRIDGE_KEY)
        if bridge is None:
            # 503 hace que Telegram reintente durante el arranque o un reinicio.
            return "", 503, {"Content-Type": "text/plain; charset=utf-8"}
        body = request.get_data(cache=False)
        if len(body) > MAX_BODY_BYTES:
            return "", 413, {"Content-Type": "text/plain; charset=utf-8"}
        status = bridge.handle(request.headers, body)
        return "", status, {"Content-Type": "text/plain; charset=utf-8"}

    @app.route("/")
    def index():
        accept = request.headers.get("Accept", "")
        if "text/html" in accept and "application/json" not in accept:
            return redirect("/dashboard")
        return health()

    return app


flask_app = create_flask_app()


def run_flask() -> None:
    port = resolve_http_port()
    server = make_server("0.0.0.0", port, flask_app, threaded=True)
    logger.info("🌐 Servidor HTTP escuchando en 0.0.0.0:%d", port)
    server.serve_forever()
