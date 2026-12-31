"""Error handler y jobs programados (heartbeat, revisión periódica, briefings) + post_init.
"""

import asyncio
import json
import logging
import traceback
from datetime import datetime, timezone
from datetime import time as dtime

from telegram import (
    Update,
)
from telegram.ext import (
    ContextTypes,
)

from src.bot import common
from src.bot.briefings import daily_briefing, weekly_digest
from src.config import (
    ADMIN_CHAT_ID,
    DAILY_BRIEF_HOUR,
    UPDATE_INTERVAL_MINUTES,
    WEBHOOK_MODE,
)
from src.db import utc_now_iso
from src.html_utils import (
    escape_html,
)
from src.keepalive import RUNTIME_STATE

logger = logging.getLogger(__name__)


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Captura errores del bot, los loguea y notifica al admin en HTML escapado."""
    logger.error("Excepción durante procesamiento de update:", exc_info=context.error)

    tb_string = "".join(traceback.format_exception(None, context.error, context.error.__traceback__))
    update_str = update.to_dict() if isinstance(update, Update) else str(update)
    message = (
        f"🚨 <b>Error en Ranking AI Bot</b>\n\n"
        f"<pre>{escape_html(json.dumps(update_str, indent=2, ensure_ascii=False)[:1000])}</pre>\n\n"
        f"<pre>{escape_html(tb_string[-2000:])}</pre>"
    )

    if ADMIN_CHAT_ID:
        try:
            await context.bot.send_message(
                chat_id=int(ADMIN_CHAT_ID),
                text=message[:4096],
                parse_mode="HTML",
            )
        except Exception as notify_err:  # noqa: BLE001
            logger.error("No se pudo notificar al admin: %s", notify_err)


# ------------------------------------------------------------------- jobs


async def heartbeat(context: ContextTypes.DEFAULT_TYPE) -> None:
    now_str = utc_now_iso()
    RUNTIME_STATE["last_heartbeat"] = now_str
    # Señal compartida para que un dashboard web separado conozca el worker local.
    await asyncio.to_thread(common.db.set_state, "bot_heartbeat", now_str)
    logger.debug("💓 Heartbeat — Bot activo a las %s UTC", now_str)


async def periodic_update(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Job principal: revisa rankings + tendencias cada UPDATE_INTERVAL_MINUTES (60 min por defecto)."""
    logger.info("🔄 [Job] Iniciando revisión periódica (%d min)...", UPDATE_INTERVAL_MINUTES)
    try:
        result = await common.get_updater(context.bot).check_and_update(force=False)
        if result["changes_detected"]:
            logger.info("📣 [Job] Cambios detectados y notificados")
        else:
            logger.info("✅ [Job] %s", result.get("message", "Verificación completada"))
    except Exception as e:
        logger.error("❌ [Job] Error en actualización periódica: %s", e, exc_info=True)


async def post_init(application) -> None:
    """Registra comandos visibles y jobs periódicos tras inicializar el bot."""
    application.bot_data["start_time"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    RUNTIME_STATE["bot_polling_active"] = not WEBHOOK_MODE
    RUNTIME_STATE["webhook_active"] = False
    RUNTIME_STATE["last_heartbeat"] = utc_now_iso()
    await asyncio.to_thread(common.db.set_state, "bot_heartbeat", RUNTIME_STATE["last_heartbeat"])
    if ADMIN_CHAT_ID:
        await asyncio.to_thread(common.db.ensure_subscriber, ADMIN_CHAT_ID)
    logger.info("🚀 Bot inicializado. Registrando jobs periódicos...")

    try:
        await application.bot.set_my_commands(
            [
                ("menu", "Explorador rápido de rankings (0 cuota)"),
                ("hoy", "Briefing del día: rankings + GitHub + HN"),
                ("semanal", "Resumen semanal de la industria"),
                ("buscar", "Buscar posición y precio de un modelo"),
                ("seguir", "Vigilar cambios de un modelo concreto"),
                ("dejar", "Dejar de vigilar un modelo"),
                ("chart", "Gráfica visual del Top actual"),
                ("alertas", "Personalizar notificaciones"),
                ("status", "Estado del sistema"),
                ("unsubscribe", "Darse de baja de alertas"),
                ("olvidar", "Borrar historial conversacional de este chat"),
            ]
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("No se pudo registrar menú de comandos en Telegram: %s", exc)

    if WEBHOOK_MODE:
        # En producción el proceso puede dormir. Actions es el único scheduler de
        # scraping y del reporte diario; aquí solo se procesan updates de Telegram.
        logger.info("✅ Bot inicializado en modo webhook; jobs programados desactivados (cron en GitHub Actions)")
        return

    # Conservar los jobs locales para desarrollo/polling, sin pings periódicos ni
    # jobs duplicados en el despliegue webhook + cron.
    update_seconds = max(60, UPDATE_INTERVAL_MINUTES * 60)
    application.job_queue.run_repeating(heartbeat, interval=60, first=60, name="heartbeat")
    application.job_queue.run_repeating(
        periodic_update,
        interval=update_seconds,
        first=45,
        name="periodic_update",
    )
    application.job_queue.run_daily(
        daily_briefing,
        time=dtime(hour=DAILY_BRIEF_HOUR, minute=0, tzinfo=timezone.utc),
        name="daily_briefing",
    )
    application.job_queue.run_daily(
        weekly_digest,
        time=dtime(hour=DAILY_BRIEF_HOUR, minute=15, tzinfo=timezone.utc),
        days=(0,),
        name="weekly_digest",
    )

    logger.info(
        "✅ Jobs locales registrados: heartbeat (1 min), periodic_update (%d min), "
        "daily_briefing (%02d:00 UTC), weekly_digest (domingos %02d:15 UTC)",
        UPDATE_INTERVAL_MINUTES,
        DAILY_BRIEF_HOUR,
        DAILY_BRIEF_HOUR,
    )
