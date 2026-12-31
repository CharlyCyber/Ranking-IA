"""Comandos de estado y administración: /status, /testalerta y /forceupdate.
"""

import asyncio
import logging
from datetime import datetime, timezone

from telegram import (
    Update,
)
from telegram.ext import (
    ContextTypes,
)

from src.bot import common
from src.bot.common import _actor_user_id, is_admin
from src.brain import (
    snapshot_age_hours,
)
from src.config import (
    ALERT_COOLDOWN_HOURS,
    APP_VERSION,
    LIVE_SEARCH_DAILY_LIMIT,
    PUBLIC_CHANNEL_ID,
    TAVILY_API_KEY,
    UPDATE_INTERVAL_MINUTES,
    WEBHOOK_MODE,
)
from src.html_utils import (
    escape_html,
)
from src.keepalive import RUNTIME_STATE

logger = logging.getLogger(__name__)


def _source_age_label(source: dict) -> str:
    """Describe la última captura exitosa de una fuente sin confundirla con su fecha de publicación."""
    raw = source.get("last_successful_fetch_at") or source.get("fetched_at")
    if not raw:
        return "último éxito sin fecha registrada"
    try:
        seen = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        if seen.tzinfo is None:
            seen = seen.replace(tzinfo=timezone.utc)
        age_minutes = max(0, int((datetime.now(timezone.utc) - seen).total_seconds() // 60))
    except (TypeError, ValueError):
        return "fecha de captura inválida"
    if age_minutes < 1:
        return "capturada hace menos de 1 min"
    if age_minutes < 60:
        return f"último éxito hace {age_minutes} min"
    return f"último éxito hace {age_minutes // 60} h {age_minutes % 60} min"


async def _read_shared_state(key: str):
    """Lee estado compartido si el adaptador de base de datos lo soporta."""
    getter = getattr(common.db, "get_state", None)
    if not callable(getter):
        return None
    return await asyncio.to_thread(getter, key)


async def status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Chequeo de salud del sistema (sin quemar cuota de IA)."""
    snapshot = await common.load_snapshot()
    age = snapshot_age_hours(snapshot)
    if snapshot:
        data_status = f"✅ Snapshot hace {age:.1f} h" if age is not None else "✅ Snapshot disponible"
        stale = [
            f"{name} ({_source_age_label(payload)})"
            for name, payload in (snapshot.get("sources") or {}).items()
            if isinstance(payload, dict) and payload.get("status") == "stale"
        ]
        if stale:
            data_status += f"\n⚠️ Fuentes stale: {', '.join(stale)}"
    else:
        data_status = "⚠️ Sin datos todavía"

    brain_ok, brain_msg = common.brain.check_health()
    brain_status = f"✅ {escape_html(brain_msg)}" if brain_ok else f"❌ {escape_html(brain_msg)}"

    (
        recent_changes,
        prefs,
        is_sub,
        total_subs,
        shared_last_check,
        shared_last_msg,
    ) = await asyncio.gather(
        asyncio.to_thread(common.db.get_changes, 30),
        asyncio.to_thread(common.db.get_subscriber_prefs, update.effective_chat.id),
        asyncio.to_thread(common.db.is_subscriber, update.effective_chat.id),
        asyncio.to_thread(common.db.list_subscribers),
        _read_shared_state("runtime:last_update_check"),
        _read_shared_state("runtime:last_update_message"),
    )
    last_check = shared_last_check or RUNTIME_STATE.get("last_update_check") or "Pendiente"
    last_msg = shared_last_msg or RUNTIME_STATE.get("last_update_message") or "Aún no ejecutada en esta sesión"
    last_change_str = (
        f"{str(recent_changes[0].get('detected_at', ''))[:16].replace('T', ' ')} UTC"
        if recent_changes
        else "Ninguno registrado aún"
    )
    turso_state = await asyncio.to_thread(common.db.turso_health)
    if turso_state["reachable"] and turso_state["readable"] and turso_state["writable"]:
        db_mode = "Turso conectado; prueba de lectura/escritura correcta (SQLite local como fallback)"
    elif turso_state["reachable"]:
        db_mode = "Turso responde, pero falla la prueba de tabla/lectura/escritura; fallback SQLite"
    elif turso_state["configured"]:
        db_mode = "Turso configurado, pero no responde; SQLite local como fallback"
    else:
        db_mode = "SQLite local (Turso no configurado)"
    review_schedule = "GitHub Actions (horario)" if WEBHOOK_MODE else f"cada {UPDATE_INTERVAL_MINUTES} min"
    channel_info = PUBLIC_CHANNEL_ID or "No configurado"
    if TAVILY_API_KEY:
        search_key = f"live_search:{datetime.now(timezone.utc).date().isoformat()}"
        used_searches = await asyncio.to_thread(common.db.limit_used, search_key, 86400)
        live_search_status = (
            f"✅ Clave configurada · límite interno del bot: "
            f"{max(0, LIVE_SEARCH_DAILY_LIMIT - used_searches)}/{LIVE_SEARCH_DAILY_LIMIT} consultas hoy UTC "
            "(no mide la cuota del proveedor)"
        )
    else:
        live_search_status = "⚠️ Sin clave Tavily; respuestas basadas en el snapshot"

    await update.message.reply_text(
        f"📊 <b>Estado del Sistema</b>\n\n"
        f"<b>Datos:</b> {escape_html(data_status)}\n"
        f"<b>Última revisión:</b> {escape_html(str(last_check)[:19].replace('T', ' '))}\n"
        f"<b>Resultado:</b> {escape_html(str(last_msg)[:140])}\n"
        f"<b>Último cambio:</b> {escape_html(last_change_str)}\n"
        f"<b>Revisión automática:</b> {escape_html(review_schedule)}\n"
        f"<b>Alertas:</b> {_alert_mode_label()}\n"
        f"<b>Base de datos:</b> {escape_html(db_mode)}\n"
        f"<b>Canal público:</b> {escape_html(channel_info)}\n"
        f"<b>Tus alertas:</b> {'✅ Activas' if is_sub else '❌ Sin suscripción'} ({escape_html(prefs.get('alerts', 'all'))})\n"
        f"<b>IA Brain:</b> {brain_status}\n"
        f"<b>Búsqueda web:</b> {escape_html(live_search_status)}\n"
        f"<b>Suscriptores activos:</b> {len(total_subs)}\n"
        f"<b>Versión:</b> {APP_VERSION}\n"
        f"<b>Uptime desde:</b> {escape_html(context.bot_data.get('start_time', 'N/A'))}",
        parse_mode="HTML",
    )


def _alert_mode_label() -> str:
    """Describe el modo de alertas activo para /status."""
    if ALERT_COOLDOWN_HOURS <= 0:
        return "avisos instantáneos (sin cooldown)"
    period = "digest diario" if ALERT_COOLDOWN_HOURS == 24 else "digest"
    return f"{period} (máx. 1 cada {ALERT_COOLDOWN_HOURS} h; repos virales al instante)"


async def test_alerta(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Envía una alerta de prueba al admin (y verifica canal público si aplica)."""
    if not is_admin(_actor_user_id(update)):
        await update.message.reply_text("🔒 Solo el administrador puede ejecutar <code>/testalerta</code>.", parse_mode="HTML")
        return

    await asyncio.to_thread(common.db.ensure_subscriber, update.effective_chat.id)
    subs = await asyncio.to_thread(common.db.list_subscribers)
    channel_status = "No configurado"
    if PUBLIC_CHANNEL_ID:
        try:
            await context.bot.send_message(
                chat_id=PUBLIC_CHANNEL_ID,
                text="🔔 <b>Prueba de conexión Ranking AI</b>\nEl canal público está listo para recibir alertas.",
                parse_mode="HTML",
            )
            channel_status = f"✅ OK ({PUBLIC_CHANNEL_ID})"
        except Exception as exc:  # noqa: BLE001
            channel_status = f"❌ Error ({str(exc)[:80]})"

    turso_state = await asyncio.to_thread(common.db.turso_health)
    if turso_state["reachable"] and turso_state["readable"] and turso_state["writable"]:
        turso_status = "✅ Lectura/escritura remota probadas"
    elif turso_state["reachable"]:
        turso_status = "⚠️ Responde, pero falló la prueba de lectura/escritura"
    elif turso_state["configured"]:
        turso_status = "⚠️ Configurado, pero sin conexión; fallback local"
    else:
        turso_status = "⚠️ No configurado; SQLite local"

    await update.message.reply_text(
        f"🔔 <b>Alerta de Prueba Enviada</b>\n\n"
        f"• <b>Tu chat ID:</b> <code>{escape_html(str(update.effective_chat.id))}</code>\n"
        f"• <b>Suscriptores activos:</b> {len(subs)}\n"
        f"• <b>Canal público:</b> {escape_html(channel_status)}\n"
        f"• <b>Turso:</b> {escape_html(turso_status)}\n"
        f"• <b>Última revisión:</b> {escape_html(str(RUNTIME_STATE.get('last_update_message') or 'Pendiente')[:120])}",
        parse_mode="HTML",
    )


async def force_update(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Fuerza una actualización manual (restringido exclusivamente al administrador)."""
    if not is_admin(_actor_user_id(update)):
        await update.message.reply_text(
            "🔒 El comando <code>/forceupdate</code> está reservado al administrador.\n"
            f"Los datos se revisan solos cada {UPDATE_INTERVAL_MINUTES} min; usa /menu o /hoy para ver el último corte.",
            parse_mode="HTML",
        )
        return

    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action="typing")
    await update.message.reply_text("🔄 Ejecutando actualización manual de fuentes...")

    try:
        result = await common.get_updater(context.bot).check_and_update(force=True)
        if result["success"]:
            msg = (
                f"✅ <b>Actualización completada</b>\n\n"
                f"📊 Fuentes consultadas: {escape_html(', '.join(result.get('sources_scraped', [])))}\n"
                f"📝 {escape_html(result.get('message', 'Datos actualizados correctamente'))}"
            )
            if result.get("events_preview"):
                msg += f"\n\n<i>Cambios detectados en este corte (no difundidos masivamente por ser manual):</i>\n\n{result['events_preview']}"
            await common.send_html(context.bot, update.effective_chat.id, msg)
        else:
            await update.message.reply_text(
                f"⚠️ <b>Aviso en actualización</b>\n\n{escape_html(result.get('message', 'Error desconocido'))}",
                parse_mode="HTML",
            )
    except Exception as e:
        logger.error("Error en force_update: %s", e, exc_info=True)
        await update.message.reply_text(f"❌ Error: {escape_html(str(e)[:200])}", parse_mode="HTML")
