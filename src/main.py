"""Punto de entrada: Agente Telegram v4 + servidor Flask (Dashboard + API pública).

Este módulo solo arranca el proceso. La lógica del bot vive en ``src/bot/``:

- ``common``     estado compartido (``db``, ``brain``, ``updater``) y envío de mensajes.
- ``keyboards``  teclados inline.
- ``commands``   comandos de usuario (/start, /menu, /alertas, /seguir, /buscar, /chart…).
- ``admin``      /status, /testalerta y /forceupdate.
- ``briefings``  /hoy (con caché), /semanal y su envío programado.
- ``callbacks``  botones inline.
- ``inline``     modo inline (@bot <modelo>).
- ``chat``       chat libre, notas de voz y /olvidar.
- ``jobs``       error handler, jobs programados y ``post_init``.

Mejoras clave v4:
- Seguridad: /forceupdate exclusivo del administrador + sanitización HTML estricta.
- Audio: notas de voz y archivos de audio se transcriben (Groq Whisper → Gemini) y se responden como texto libre.
- Eficiencia de cuota: /hoy cacheado por snapshot (1 llamada LLM sirve a miles de lectores).
- UX a 0 tokens: menús interactivos con botones Inline, buscador /buscar, gráficas /chart
  y preferencias de alertas por categoría (/alertas).
- Crecimiento orgánico: Modo Inline (@bot <modelo>) para compartir rankings en cualquier grupo
  a coste cero + soporte de Telegram Mini App y Canal Público.
"""

import logging
import os
import threading

from src.config import APP_MODE, DISABLE_PLAYWRIGHT, TELEGRAM_TOKEN
from src.keepalive import RUNTIME_STATE, run_flask

# Se configura antes de importar ``src.bot`` (que crea la BD y el cliente LLM al cargarse)
# para no perder los logs de arranque.
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)


def ensure_chromium() -> None:
    """Instala Chromium en segundo plano si falta (sin bloquear el puerto HTTP al arrancar)."""
    if DISABLE_PLAYWRIGHT:
        RUNTIME_STATE["chromium_ready"] = False
        logger.info("⏭️ DISABLE_PLAYWRIGHT activo: se omite descarga/uso de Chromium.")
        return
    if os.getenv("SKIP_CHROMIUM_INSTALL", "").lower() in ("1", "true", "yes"):
        RUNTIME_STATE["chromium_ready"] = True
        logger.info("⏭️ SKIP_CHROMIUM_INSTALL activo: Chromium preinstalado en contenedor.")
        return
    try:
        import subprocess
        import sys

        subprocess.run(
            [sys.executable, "-m", "playwright", "install", "chromium", "chromium-headless-shell"],
            check=True,
            timeout=600,
            capture_output=True,
        )
        RUNTIME_STATE["chromium_ready"] = True
        logger.info("🌐 Chromium de Playwright disponible")
    except Exception as exc:  # noqa: BLE001
        logger.error("❌ No se pudo preparar Chromium para Playwright: %s", exc)


def build_application():
    """Construye la aplicación de Telegram con todos los handlers registrados."""
    from telegram.ext import (
        ApplicationBuilder,
        CallbackQueryHandler,
        CommandHandler,
        InlineQueryHandler,
        MessageHandler,
        filters,
    )

    from src.bot.admin import force_update, status, test_alerta
    from src.bot.briefings import hoy, semanal_cmd
    from src.bot.callbacks import handle_callback
    from src.bot.chat import handle_message, handle_voice_message, olvidar_cmd
    from src.bot.commands import (
        alertas_cmd,
        buscar_cmd,
        chart_cmd,
        dejar_cmd,
        menu_cmd,
        seguir_cmd,
        start,
        subscribe,
        unsubscribe,
    )
    from src.bot.inline import handle_inline_query
    from src.bot.jobs import error_handler, post_init

    application = (
        ApplicationBuilder()
        .token(TELEGRAM_TOKEN)
        .connect_timeout(30.0)
        .read_timeout(30.0)
        .write_timeout(30.0)
        .pool_timeout(30.0)
        .connection_pool_size(8)
        .post_init(post_init)
        .build()
    )

    commands = {
        "start": start,
        "menu": menu_cmd,
        "subscribe": subscribe,
        "alertas": alertas_cmd,
        "seguir": seguir_cmd,
        "dejar": dejar_cmd,
        "unsubscribe": unsubscribe,
        "buscar": buscar_cmd,
        "semanal": semanal_cmd,
        "chart": chart_cmd,
        "status": status,
        "testalerta": test_alerta,
        "forceupdate": force_update,
        "hoy": hoy,
        "olvidar": olvidar_cmd,
    }
    for name, handler in commands.items():
        application.add_handler(CommandHandler(name, handler))
    application.add_handler(CallbackQueryHandler(handle_callback))
    application.add_handler(InlineQueryHandler(handle_inline_query))
    application.add_handler(MessageHandler(filters.TEXT & (~filters.COMMAND), handle_message))
    application.add_handler(MessageHandler(filters.VOICE | filters.AUDIO, handle_voice_message))
    application.add_error_handler(error_handler)
    return application


def main() -> None:
    os.makedirs("data", exist_ok=True)

    # all conserva el modo combinado; bot permite separar worker y web en despliegues escalables.
    flask_thread = None
    if APP_MODE in {"all", "web"}:
        flask_thread = threading.Thread(target=run_flask, name="FlaskKeepAlive", daemon=True)
        flask_thread.start()
        logger.info("🌐 Servidor HTTP iniciado inmediatamente para healthcheck/dashboard")

    if APP_MODE == "web":
        logger.info("Modo web: para producción usa Gunicorn con src.keepalive:flask_app")
        flask_thread.join()
        return
    if not TELEGRAM_TOKEN:
        logger.error("❌ Falta TELEGRAM_TOKEN para el modo bot; el modo web puede ejecutarse sin bot.")
        if flask_thread:
            flask_thread.join()
            return
        raise SystemExit(1)

    from telegram import Update

    # Playwright solo se prepara en el worker que actualiza las fuentes.
    threading.Thread(target=ensure_chromium, name="ChromiumSetup", daemon=True).start()
    application = build_application()
    logger.info("🤖 Bot y Dashboard Web iniciados. Polling resiliente activado...")
    application.run_polling(
        drop_pending_updates=True,
        poll_interval=1.0,
        timeout=30,
        allowed_updates=Update.ALL_TYPES,
    )


if __name__ == "__main__":
    main()
