"""Recepción segura de actualizaciones de Telegram por webhook.

En modo webhook el proceso no mantiene long polling: Telegram envía cada
actualización por HTTPS a ``/telegram-webhook``. Esto permite que Render Free
duerma entre mensajes y que GitHub Actions sea el único proceso que programa
las revisiones de datos.

El puente se integra con el servidor Flask existente. La petición HTTP corre en
otro hilo; por eso la actualización se encola mediante ``loop.call_soon_threadsafe``.
"""

import hmac
import json
import logging

from telegram import Update

logger = logging.getLogger(__name__)

WEBHOOK_PATH = "/telegram-webhook"
SECRET_HEADER = "X-Telegram-Bot-Api-Secret-Token"
MAX_BODY_BYTES = 1_000_000
WEBHOOK_BRIDGE_KEY = "ranking_ia_webhook_bridge"


class WebhookBridge:
    """Valida peticiones de Telegram y encola las actualizaciones en la app."""

    def __init__(self, application, secret: str, loop):
        self.application = application
        self.secret = secret
        self.loop = loop

    def handle(self, headers, body: bytes) -> int:
        """Devuelve el código HTTP que debe responder a Telegram."""
        provided = headers.get(SECRET_HEADER) or ""
        if not hmac.compare_digest(provided.encode("utf-8"), self.secret.encode("utf-8")):
            logger.warning("Webhook rechazado: secreto no válido")
            return 403
        try:
            data = json.loads(body.decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("La actualización debe ser un objeto JSON")
            update = Update.de_json(data, self.application.bot)
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            logger.warning("Webhook rechazado: cuerpo JSON no válido (%s)", exc)
            return 400
        if update is None:
            return 400
        try:
            # El servidor HTTP corre en otro hilo: la cola asyncio se toca desde
            # su bucle. Si está cerrado, Telegram debe reintentar más tarde.
            self.loop.call_soon_threadsafe(self.application.update_queue.put_nowait, update)
        except RuntimeError:
            return 503
        return 200
