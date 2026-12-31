"""Punto de entrada: bot de Telegram + Dashboard/API + webhook opcional.

La lógica del bot vive en ``src/bot/``. En producción con ``PUBLIC_URL`` se usa
webhook; sin URL pública se conserva long polling para desarrollo local. El
scraping horario y el briefing diario son trabajo de GitHub Actions, no jobs que
dependan de que el servicio de Render esté despierto.
"""

import asyncio
import logging
import os
import signal
import threading

from telegram import Update

from src.config import (
    APP_MODE,
    DISABLE_PLAYWRIGHT,
    PUBLIC_URL,
    SKIP_CHROMIUM_INSTALL,
    TELEGRAM_TOKEN,
    WEBHOOK_MODE,
    WEBHOOK_SECRET,
)
from src.keepalive import RUNTIME_STATE, flask_app, run_flask
from src.webhook import WEBHOOK_BRIDGE_KEY, WEBHOOK_PATH, WebhookBridge

# Se configura antes de importar ``src.bot`` (que crea la BD y el cliente LLM al
# cargarse) para no perder los logs de arranque.
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)


def ensure_chromium() -> None:
    """Instala Chromium en segundo plano si falta (solo worker local/polling)."""
    if DISABLE_PLAYWRIGHT:
        RUNTIME_STATE["chromium_ready"] = False
        logger.info("⏭️ DISABLE_PLAYWRIGHT activo: se omite descarga/uso de Chromium.")
        return
    if SKIP_CHROMIUM_INSTALL:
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


async def _wait_or_stop(stop: asyncio.Event, seconds: float) -> None:
    try:
        await asyncio.wait_for(stop.wait(), timeout=seconds)
    except asyncio.TimeoutError:
        pass


async def _run_webhook(app, http_app, base_url: str, secret: str) -> None:
    """Ejecuta el bot recibiendo updates por webhook hasta SIGTERM/SIGINT.

    El arranque y el registro del webhook reintentan ante fallos transitorios de
    Telegram. Al apagar no se borra el webhook: Telegram puede mantener updates
    pendientes mientras Render está dormido o reiniciando el servicio.
    """
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):
            pass

    initialized = started = False
    try:
        while not stop.is_set():
            try:
                await app.initialize()
                initialized = True
                break
            except Exception as exc:  # noqa: BLE001
                logger.warning("No se pudo inicializar el bot (%s); reintento en 10 s", exc)
                await _wait_or_stop(stop, 10)

        if initialized:
            if app.post_init:
                await app.post_init(app)
            await app.start()
            started = True

        while initialized and not stop.is_set():
            try:
                registered = await app.bot.set_webhook(
                    url=base_url.rstrip("/") + WEBHOOK_PATH,
                    secret_token=secret,
                    allowed_updates=Update.ALL_TYPES,
                    drop_pending_updates=False,
                )
                if not registered:
                    raise RuntimeError("Telegram rechazó el registro del webhook")
                break
            except Exception as exc:  # noqa: BLE001
                logger.warning("No se pudo registrar el webhook (%s); reintento en 10 s", exc)
                await _wait_or_stop(stop, 10)

        if started and not stop.is_set():
            http_app.config[WEBHOOK_BRIDGE_KEY] = WebhookBridge(app, secret, loop)
            RUNTIME_STATE["webhook_active"] = True
            logger.info("Webhook activo en %s%s", base_url.rstrip("/"), WEBHOOK_PATH)
            await stop.wait()
    finally:
        http_app.config.pop(WEBHOOK_BRIDGE_KEY, None)
        RUNTIME_STATE["webhook_active"] = False
        if started:
            await app.stop()
        if initialized:
            await app.shutdown()
            if app.post_shutdown:
                await app.post_shutdown(app)


def main() -> None:
    os.makedirs("data", exist_ok=True)

    # El modo web explícito no necesita token ni Telegram. En los demás modos con
    # webhook hay que abrir Flask aunque APP_MODE=bot, porque recibe las peticiones.
    if APP_MODE == "web":
        flask_thread = threading.Thread(target=run_flask, name="FlaskWeb", daemon=True)
        flask_thread.start()
        logger.info("🌐 Servidor web iniciado; modo web sin worker de Telegram")
        flask_thread.join()
        return

    if not TELEGRAM_TOKEN:
        raise SystemExit("Falta TELEGRAM_TOKEN para el modo bot")

    if APP_MODE == "all" or WEBHOOK_MODE:
        threading.Thread(target=run_flask, name="FlaskWebhook", daemon=True).start()
        logger.info("🌐 Servidor HTTP iniciado para Dashboard/API/webhook")

    if not WEBHOOK_MODE:
        # El scraping de producción lo hace Actions; este worker solo necesita
        # Chromium si se ejecuta localmente con polling y actualizaciones propias.
        threading.Thread(target=ensure_chromium, name="ChromiumSetup", daemon=True).start()

    application = build_application()
    if WEBHOOK_MODE:
        logger.info("🤖 Bot en modo webhook (%s); no se inicia long polling", PUBLIC_URL)
        asyncio.run(_run_webhook(application, flask_app, PUBLIC_URL, WEBHOOK_SECRET))
        return

    logger.info("🤖 Bot y Dashboard Web iniciados. Polling local activado...")
    application.run_polling(
        drop_pending_updates=True,
        poll_interval=1.0,
        timeout=30,
        allowed_updates=Update.ALL_TYPES,
    )


if __name__ == "__main__":
    main()
