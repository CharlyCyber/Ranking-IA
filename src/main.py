"""Punto de entrada: Agente Telegram v4 + servidor Flask (Dashboard + API pública).

Mejoras clave v4:
- Seguridad: /forceupdate exclusivo del administrador + sanitización HTML estricta.
- Audio: notas de voz y archivos de audio se transcriben (Groq Whisper → Gemini) y se responden como texto libre.
- Eficiencia de cuota: /hoy cacheado por snapshot (1 llamada LLM sirve a miles de lectores).
- UX a 0 tokens: menús interactivos con botones Inline, buscador /buscar, gráficas /chart
  y preferencias de alertas por categoría (/alertas).
- Crecimiento orgánico: Modo Inline (@bot <modelo>) para compartir rankings en cualquier grupo
  a coste cero + soporte de Telegram Mini App y Canal Público.
"""

import asyncio
import hashlib
import json
import logging
import os
import threading
import traceback
from datetime import datetime, timezone
from datetime import time as dtime
from uuid import uuid4

import httpx
from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InlineQueryResultArticle,
    InputTextMessageContent,
    Update,
    WebAppInfo,
)
from telegram.ext import (
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    InlineQueryHandler,
    MessageHandler,
    filters,
)

from src.brain import (
    budget_remaining,
    build_context,
    get_brain,
    snapshot_age_hours,
    snapshot_briefing_parts,
)
from src.config import (
    ADMIN_CHAT_ID,
    ADMIN_USER_ID,
    ALERT_COOLDOWN_HOURS,
    APP_MODE,
    DAILY_BRIEF_HOUR,
    DATA_JSON_URL,
    DISABLE_PLAYWRIGHT,
    LIVE_SEARCH_DAILY_LIMIT,
    PUBLIC_CHANNEL_ID,
    PUBLIC_URL,
    TAVILY_API_KEY,
    TELEGRAM_TOKEN,
    UPDATE_INTERVAL_MINUTES,
    USER_RATE_LIMIT,
)
from src.db import Database, utc_now_iso
from src.html_utils import (
    escape_html,
    sanitize_telegram_html,
    split_html_message,
    strip_html,
)
from src.insights import (
    build_quickchart_url,
    render_category_card,
    render_model_card_html,
    search_models,
)
from src.keepalive import RUNTIME_STATE, run_flask, self_ping
from src.live_search import search_live_web
from src.send_guard import (
    breaker_warning_text,
    claim_breaker_warning,
    release_breaker_warning,
    release_send_slot,
    render_stale_warning,
    try_acquire_send_slot,
)
from src.transcriber import (
    MAX_AUDIO_BYTES,
    AudioTooLargeError,
    transcribe_audio,
    transcription_available,
)
from src.trending import render_trending_brief
from src.updater import DataUpdater

# --- Configuración de Logging ---
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

brain = get_brain()
db = Database()

updater: DataUpdater | None = None


def get_updater(bot=None) -> DataUpdater:
    """Obtiene la instancia única de DataUpdater."""
    global updater
    if updater is None:
        updater = DataUpdater(bot=bot)
    elif bot is not None:
        updater.bot = bot
    return updater


# --------------------------------------------------------------- rate limiting
# Los límites persistentes y atómicos viven en Database.consume_limit.

def is_admin(user_id: int | str | None) -> bool:
    """Comprueba el ID numérico del usuario (compatible con CHAT_ID en despliegues antiguos)."""
    admin_id = ADMIN_USER_ID or ADMIN_CHAT_ID
    if not admin_id or user_id is None:
        return False
    return str(user_id).strip() == str(admin_id).strip()


def _actor_user_id(update: Update) -> int | str | None:
    """Usa la identidad del usuario, no el ID del grupo donde se emitió el comando."""
    user = getattr(update, "effective_user", None)
    if user is not None:
        return user.id
    chat = getattr(update, "effective_chat", None)
    return getattr(chat, "id", None)


# ------------------------------------------------------------- envío de mensajes


def split_message(text: str, limit: int = 4000) -> list[str]:
    """Parte un mensaje en trozos <= limit respetando párrafos y etiquetas HTML."""
    return split_html_message(text, limit=limit)


def _strip_html(text: str) -> str:
    """Fallback plano si Telegram rechaza el HTML."""
    return strip_html(text)


async def send_html(bot, chat_id: int | str, text: str, reply_markup=None) -> bool:
    """Envía en HTML sanitizado con fallback a texto plano por chunk.

    Devuelve True solo si todos los fragmentos se entregaron (en HTML o en plano).
    """
    chunks = split_message(text)
    all_ok = True
    for idx, chunk in enumerate(chunks):
        markup = reply_markup if idx == len(chunks) - 1 else None
        try:
            await bot.send_message(chat_id=chat_id, text=chunk, parse_mode="HTML", reply_markup=markup)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Fallo envío HTML (%s); reintentando plano.", exc)
            try:
                await bot.send_message(chat_id=chat_id, text=_strip_html(chunk), reply_markup=markup)
            except Exception as exc2:  # noqa: BLE001
                logger.error("Fallo envío a %s: %s", chat_id, exc2)
                all_ok = False
    return all_ok


# ------------------------------------------------------------------- snapshot


async def load_snapshot() -> dict | None:
    """Carga el snapshot estructurado unificado: SQLite/Turso → fichero local → respaldo GitHub Raw."""
    snap = await asyncio.to_thread(db.get_or_seed_latest_snapshot)
    if isinstance(snap, dict) and isinstance(snap.get("data"), dict):
        return snap["data"]

    path = os.path.join("data", "rankings.json")
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Snapshot local ilegible: %s", exc)

    if DATA_JSON_URL:
        try:
            async with httpx.AsyncClient() as client:
                resp = await client.get(DATA_JSON_URL, timeout=10)
                if resp.status_code == 200:
                    data = resp.json()
                    if isinstance(data, dict):
                        logger.info("Snapshot cargado desde respaldo remoto.")
                        return data
        except Exception as exc:  # noqa: BLE001
            logger.warning("No se pudo cargar desde respaldo remoto: %s", exc)

    return None


# ------------------------------------------------------------- teclados inline


def build_main_keyboard() -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton("🏆 Top General", callback_data="view:general"),
            InlineKeyboardButton("💻 Top Coding", callback_data="view:coding"),
        ],
        [
            InlineKeyboardButton("🎬 Multimodal", callback_data="view:multimodal"),
            InlineKeyboardButton("⚡ Uso OpenRouter", callback_data="view:openrouter"),
        ],
        [
            InlineKeyboardButton("🆓 Gratis & Precio", callback_data="view:free"),
            InlineKeyboardButton("☀️ Briefing /hoy", callback_data="view:hoy"),
        ],
        [
            InlineKeyboardButton("📈 Gráfico Top", callback_data="view:chart"),
            InlineKeyboardButton("🔔 Mis Alertas", callback_data="prefs:open"),
        ],
    ]
    if PUBLIC_URL.startswith("https://"):
        rows.append(
            [InlineKeyboardButton("📱 Abrir Dashboard Interactivo", web_app=WebAppInfo(url=f"{PUBLIC_URL}/dashboard"))]
        )
    return InlineKeyboardMarkup(rows)


def build_prefs_keyboard(prefs: dict) -> InlineKeyboardMarkup:
    cur = prefs.get("alerts", "all")
    brief_on = bool(prefs.get("daily_brief", True))

    def mark(val: str, label: str) -> str:
        return f"✅ {label}" if cur == val else label

    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(mark("all", "Todas las alertas"), callback_data="prefs:alerts:all"),
                InlineKeyboardButton(mark("top1", "Solo Nuevo #1"), callback_data="prefs:alerts:top1"),
            ],
            [
                InlineKeyboardButton(mark("coding", "Solo Coding/UI"), callback_data="prefs:alerts:coding"),
                InlineKeyboardButton(mark("watched", "Solo seguidos"), callback_data="prefs:alerts:watched"),
            ],
            [
                InlineKeyboardButton(mark("none", "Silenciar alertas"), callback_data="prefs:alerts:none"),
            ],
            [
                InlineKeyboardButton(
                    f"{'✅' if brief_on else '⬜'} Briefing matutino /hoy",
                    callback_data="prefs:toggle_brief",
                )
            ],
            [InlineKeyboardButton("⬅️ Volver al menú", callback_data="view:menu")],
        ]
    )


def _format_prefs_header(prefs: dict, title: str) -> str:
    watched = prefs.get("watch_models") or []
    watch_line = (
        f"\n👀 <b>Modelos seguidos:</b> {escape_html(', '.join(watched))}"
        if watched
        else "\n💡 <i>Tip: usa</i> <code>/seguir claude</code> <i>para vigilar un modelo concreto.</i>"
    )
    return f"{title}{watch_line}"


# ------------------------------------------------------------------ handlers


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Bienvenida + alta como suscriptor + panel interactivo a 0 tokens."""
    chat_id = str(update.effective_chat.id)
    await asyncio.to_thread(db.add_subscriber, chat_id)
    channel_line = f"📢 Canal público rápido: <b>{escape_html(PUBLIC_CHANNEL_ID)}</b>\n" if PUBLIC_CHANNEL_ID else ""
    search_line = (
        "🔎 <b>Búsqueda web:</b> clave configurada; se intenta buscar en cada pregunta abierta.\n"
        if TAVILY_API_KEY
        else "🔎 <b>Búsqueda web:</b> no configurada; responderé con el snapshot disponible.\n"
    )
    await update.message.reply_text(
        "¡Hola! Soy <b>Ranking AI Agent</b> 🏆, herramienta open-source para explorar rankings de IA.\n\n"
        "📊 <b>Fuentes:</b> LMSYS Arena, OpenRouter, Design Arena, GitHub AI, Hugging Face y HN; revisa la hora del snapshot.\n"
        "⚡ <b>Consultas instantáneas:</b> usa los botones o <code>/buscar claude</code>.\n"
        f"{search_line}"
        "🧠 Las preguntas abiertas usan proveedores de IA configurados; no envíes información sensible.\n"
        "🔍 <b>Modo Inline en cualquier grupo:</b> escribe mi @usuario seguido de un modelo.\n"
        f"{channel_line}\n"
        "<b>Comandos principales:</b>\n"
        "• /menu — explorador interactivo de rankings\n"
        "• /hoy — briefing diario de rankings + tendencias\n"
        "• /semanal — resumen semanal de la industria\n"
        "• /buscar <i>modelo</i> — ficha rápida de posiciones y precios\n"
        "• /seguir <i>modelo</i> — vigilar cambios de un modelo concreto\n"
        "• /chart — gráfica visual del Top actual\n"
        "• /alertas — personalizar qué avisos recibes\n"
        "• /olvidar — borrar mi historial conversacional\n"
        "• /unsubscribe — darte de baja\n\n"
        "👇 Pulsa una categoría o escríbeme cualquier pregunta en lenguaje natural:",
        parse_mode="HTML",
        reply_markup=build_main_keyboard(),
    )


async def menu_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        "🧭 <b>Explorador Rápido de Rankings IA</b>\nElige qué quieres consultar al instante:",
        parse_mode="HTML",
        reply_markup=build_main_keyboard(),
    )


async def subscribe(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = str(update.effective_chat.id)
    await asyncio.to_thread(db.add_subscriber, chat_id)
    prefs = await asyncio.to_thread(db.get_subscriber_prefs, chat_id)
    await update.message.reply_text(
        _format_prefs_header(
            prefs,
            "✅ <b>¡Suscripción activa!</b>\n"
            "Personaliza abajo qué tipo de alertas prefieres recibir para evitar ruido:",
        ),
        parse_mode="HTML",
        reply_markup=build_prefs_keyboard(prefs),
    )


async def alertas_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = str(update.effective_chat.id)
    prefs = await asyncio.to_thread(db.get_subscriber_prefs, chat_id)
    await update.message.reply_text(
        _format_prefs_header(
            prefs,
            "🔔 <b>Preferencias de Notificaciones</b>\nElige qué avisos automáticos quieres recibir:",
        ),
        parse_mode="HTML",
        reply_markup=build_prefs_keyboard(prefs),
    )


async def seguir_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Añade un modelo o término a la lista de vigilancia personalizada."""
    chat_id = str(update.effective_chat.id)
    query = " ".join(context.args or []).strip()
    if not query:
        watched = await asyncio.to_thread(db.get_watched_models, chat_id)
        if watched:
            items = ", ".join(f"<code>{escape_html(w)}</code>" for w in watched)
            msg = (
                f"👀 <b>Modelos que estás vigilando:</b> {items}\n\n"
                "Para añadir otro: <code>/seguir deepseek</code>\n"
                "Para dejar de seguir: <code>/dejar deepseek</code>"
            )
        else:
            msg = (
                "👀 Aún no sigues ningún modelo específico.\n"
                "Uso: <code>/seguir nombre</code> (ej. <code>/seguir claude</code>, "
                "<code>/seguir deepseek</code>, <code>/seguir gpt-5</code>)."
            )
        await update.message.reply_text(msg, parse_mode="HTML")
        return

    watched = await asyncio.to_thread(db.add_watched_model, chat_id, query)
    prefs = await asyncio.to_thread(db.get_subscriber_prefs, chat_id)
    items = ", ".join(f"<code>{escape_html(w)}</code>" for w in watched)
    await update.message.reply_text(
        f"✅ Ahora vigilas <b>{escape_html(query)}</b>.\n"
        f"👀 <b>Lista actual:</b> {items}\n\n"
        "<i>Si solo quieres alertas de tus modelos seguidos, pulsa «Solo seguidos» abajo "
        "(en modos «Solo Nuevo #1» y «Solo Coding/UI» también se suman automáticamente).</i>",
        parse_mode="HTML",
        reply_markup=build_prefs_keyboard(prefs),
    )


async def dejar_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Elimina un modelo de la lista de vigilancia personalizada."""
    chat_id = str(update.effective_chat.id)
    query = " ".join(context.args or []).strip()
    if not query:
        await update.message.reply_text(
            "Uso: <code>/dejar nombre</code> (o <code>/dejar all</code> para limpiar la lista).",
            parse_mode="HTML",
        )
        return
    watched = await asyncio.to_thread(db.remove_watched_model, chat_id, query)
    if watched:
        items = ", ".join(f"<code>{escape_html(w)}</code>" for w in watched)
        msg = f"🗑 Actualizado. <b>Sigues vigilando:</b> {items}"
    else:
        msg = "🗑 Lista de modelos seguidos vacía."
    await update.message.reply_text(msg, parse_mode="HTML")


async def unsubscribe(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await asyncio.to_thread(db.remove_subscriber, str(update.effective_chat.id))
    await update.message.reply_text(
        "👋 Baja realizada. Ya no recibirás alertas automáticas. Vuelve con /subscribe cuando quieras.",
        parse_mode="HTML",
    )


async def buscar_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Búsqueda instantánea de modelos a 0 tokens."""
    query = " ".join(context.args or []).strip()
    if not query:
        await update.message.reply_text(
            "🔎 Uso: <code>/buscar nombre</code> (ej. <code>/buscar claude</code>, <code>/buscar deepseek</code>).",
            parse_mode="HTML",
        )
        return
    snapshot = await load_snapshot()
    matches = search_models(snapshot, query, limit=4)
    if not matches:
        await update.message.reply_text(
            f"No encontré modelos que coincidan con <b>{escape_html(query[:50])}</b> en el snapshot actual.",
            parse_mode="HTML",
        )
        return
    body = "\n\n──────────────\n\n".join(render_model_card_html(m) for m in matches)
    await send_html(context.bot, update.effective_chat.id, body)


def _build_chart_caption(arena_models: list[dict], generated_at: str | dict | None = None) -> str:
    """Construye un pie de foto completo (<1000 chars) con el Top 8 actual y fecha de corte."""
    if isinstance(generated_at, dict):
        generated_at = generated_at.get("generated_at")
    medals = {1: "🥇", 2: "🥈", 3: "🥉"}
    lines = ["📈 <b>Top IA General (LMSYS Arena · ELO)</b>"]
    if generated_at:
        lines.append(f"🕒 <i>Corte actualizado: {escape_html(str(generated_at)[:16].replace('T', ' '))} UTC</i>")
    lines.append("")
    text_rows = [m for m in arena_models if m.get("category") in ("Text", None)] or arena_models
    sorted_rows = sorted(text_rows, key=lambda m: m.get("rank", 999))[:8]
    for m in sorted_rows:
        rk = m.get("rank", "?")
        badge = medals.get(rk, f"<b>{rk}.</b>")
        score = m.get("score")
        metric = f" — <code>{score}</code> pts" if score is not None else ""
        lines.append(f"{badge} <b>{escape_html(m.get('model'))}</b>{metric}")
    lines.append("\n💡 <i>Más puntos = mayor calidad votada a ciegas por humanos. Usa /menu para ver Código, Webs y Gratis.</i>")
    return "\n".join(lines)[:1000]


async def chart_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Envía gráfica PNG compartible del Top Arena actual vía QuickChart (gratis)."""
    snapshot = await load_snapshot()
    arena_models = [
        m
        for m in (((snapshot or {}).get("sources") or {}).get("arena") or {}).get("models", [])
        if m.get("category") in ("Text", None)
    ]
    url = build_quickchart_url(arena_models, title="LMSYS Arena · Top IA General (ELO)")
    if not url:
        await update.message.reply_text("⚠️ Aún no hay suficientes puntuaciones ELO para generar la gráfica.")
        return
    caption = _build_chart_caption(arena_models, (snapshot or {}).get("generated_at"))
    try:
        await context.bot.send_photo(
            chat_id=update.effective_chat.id,
            photo=url,
            caption=caption,
            parse_mode="HTML",
            reply_markup=build_main_keyboard(),
        )
    except Exception:  # noqa: BLE001 - fallback a enlace directo si Telegram no puede descargar la imagen
        await update.message.reply_text(
            f"{caption}\n\n🔗 <a href=\"{escape_html(url)}\">Abrir gráfica completa</a>",
            parse_mode="HTML",
            reply_markup=build_main_keyboard(),
        )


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


async def status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Chequeo de salud del sistema (sin quemar cuota de IA)."""
    snapshot = await load_snapshot()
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

    brain_ok, brain_msg = brain.check_health()
    brain_status = f"✅ {escape_html(brain_msg)}" if brain_ok else f"❌ {escape_html(brain_msg)}"

    last_check = RUNTIME_STATE.get("last_update_check") or "Pendiente"
    last_msg = RUNTIME_STATE.get("last_update_message") or "Aún no ejecutada en esta sesión"
    recent_changes, prefs, is_sub, total_subs = await asyncio.gather(
        asyncio.to_thread(db.get_changes, 30),
        asyncio.to_thread(db.get_subscriber_prefs, update.effective_chat.id),
        asyncio.to_thread(db.is_subscriber, update.effective_chat.id),
        asyncio.to_thread(db.list_subscribers),
    )
    last_change_str = (
        f"{str(recent_changes[0].get('detected_at', ''))[:16].replace('T', ' ')} UTC"
        if recent_changes
        else "Ninguno registrado aún"
    )
    turso_state = await asyncio.to_thread(db.turso_health)
    if turso_state["reachable"] and turso_state["readable"] and turso_state["writable"]:
        db_mode = "Turso conectado; prueba de lectura/escritura correcta (SQLite local como fallback)"
    elif turso_state["reachable"]:
        db_mode = "Turso responde, pero falla la prueba de tabla/lectura/escritura; fallback SQLite"
    elif turso_state["configured"]:
        db_mode = "Turso configurado, pero no responde; SQLite local como fallback"
    else:
        db_mode = "SQLite local (Turso no configurado)"
    channel_info = PUBLIC_CHANNEL_ID or "No configurado"
    if TAVILY_API_KEY:
        search_key = f"live_search:{datetime.now(timezone.utc).date().isoformat()}"
        used_searches = await asyncio.to_thread(db.limit_used, search_key, 86400)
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
        f"<b>Revisión automática:</b> cada {UPDATE_INTERVAL_MINUTES} min\n"
        f"<b>Alertas:</b> {_alert_mode_label()}\n"
        f"<b>Base de datos:</b> {escape_html(db_mode)}\n"
        f"<b>Canal público:</b> {escape_html(channel_info)}\n"
        f"<b>Tus alertas:</b> {'✅ Activas' if is_sub else '❌ Sin suscripción'} ({escape_html(prefs.get('alerts', 'all'))})\n"
        f"<b>IA Brain:</b> {brain_status}\n"
        f"<b>Búsqueda web:</b> {escape_html(live_search_status)}\n"
        f"<b>Suscriptores activos:</b> {len(total_subs)}\n"
        f"<b>Versión:</b> 4.4.0\n"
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

    await asyncio.to_thread(db.ensure_subscriber, update.effective_chat.id)
    subs = await asyncio.to_thread(db.list_subscribers)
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

    turso_state = await asyncio.to_thread(db.turso_health)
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
        result = await get_updater(context.bot).check_and_update(force=True)
        if result["success"]:
            msg = (
                f"✅ <b>Actualización completada</b>\n\n"
                f"📊 Fuentes consultadas: {escape_html(', '.join(result.get('sources_scraped', [])))}\n"
                f"📝 {escape_html(result.get('message', 'Datos actualizados correctamente'))}"
            )
            if result.get("events_preview"):
                msg += f"\n\n<i>Cambios detectados en este corte (no difundidos masivamente por ser manual):</i>\n\n{result['events_preview']}"
            await send_html(context.bot, update.effective_chat.id, msg)
        else:
            await update.message.reply_text(
                f"⚠️ <b>Aviso en actualización</b>\n\n{escape_html(result.get('message', 'Error desconocido'))}",
                parse_mode="HTML",
            )
    except Exception as e:
        logger.error("Error en force_update: %s", e, exc_info=True)
        await update.message.reply_text(f"❌ Error: {escape_html(str(e)[:200])}", parse_mode="HTML")


# ------------------------------------------------------------------- /hoy (con caché)


def _rankings_digest(snapshot: dict | None, changes: list[dict] | None = None) -> str:
    """Resumen completo y claro de rankings para el briefing: cambios + General + Código/Web."""
    parts: list[str] = []

    if changes is None:
        changes = db.get_changes(days=1)
    if changes:
        parts.append("🚨 <b>Cambios detectados (últimas 24 h)</b>")
        for c in changes[:3]:
            parts.append(f"• {escape_html(c['summary'][:400])}")

    if isinstance(snapshot, dict):
        arena = (snapshot.get("sources") or {}).get("arena") or {}
        arena_models = arena.get("models") or []
        top_text = sorted(
            [m for m in arena_models if m.get("category") in ("Text", None) and m.get("rank", 99) <= 6],
            key=lambda m: m.get("rank", 99),
        )
        if top_text:
            parts.append("🏆 <b>Top IA General (LMSYS Arena · ELO)</b>")
            for m in top_text:
                parts.append(f"  {m['rank']}. <b>{escape_html(m['model'])}</b> — <code>{m.get('score')}</code> elo")

        top_code = sorted(
            [m for m in arena_models if m.get("category") == "Code" and m.get("rank", 99) <= 4],
            key=lambda m: m.get("rank", 99),
        )
        if top_code:
            parts.append("\n💻 <b>Top Programación (Arena · Code)</b>")
            for m in top_code:
                parts.append(f"  {m['rank']}. <b>{escape_html(m['model'])}</b> — <code>{m.get('score')}</code> elo")

        top_web = sorted(
            [m for m in arena_models if m.get("category") == "WebDev" and m.get("rank", 99) <= 3],
            key=lambda m: m.get("rank", 99),
        )
        if top_web:
            parts.append("\n🌐 <b>Top Desarrollo Web (Arena · WebDev)</b>")
            for m in top_web:
                parts.append(f"  {m['rank']}. <b>{escape_html(m['model'])}</b> — <code>{m.get('score')}</code> elo")

    if not parts:
        return "<i>Aún no hay cambios registrados hoy.</i>"
    return "\n".join(parts)


async def build_hoy_text() -> str:
    """Compone el briefing /hoy y lo cachea por snapshot para no gastar cuota repetida."""
    snapshot = await load_snapshot()
    # El aviso de fuentes caídas depende del día (no solo del snapshot): forma parte
    # de la clave de caché para no servir un /hoy cacheado sin el aviso.
    stale_note = render_stale_warning(snapshot)
    stale_block = f"\n\n{stale_note}" if stale_note else ""
    stale_tag = hashlib.sha1(stale_note.encode("utf-8")).hexdigest()[:8] if stale_note else "ok"
    cache_key = (
        f"hoy:v4.5:{snapshot.get('generated_at')}:{stale_tag}"
        if isinstance(snapshot, dict) and snapshot.get("generated_at")
        else ""
    )
    if cache_key:
        cached = await asyncio.to_thread(db.get_briefing_cache, cache_key)
        if cached:
            return cached

    changes_24h = await asyncio.to_thread(db.get_changes, 1)
    rankings = _rankings_digest(snapshot, changes=changes_24h)
    sources = (snapshot or {}).get("sources") or {}
    trending = render_trending_brief(
        sources.get("github") or {},
        sources.get("hackernews") or {},
        sources.get("huggingface"),
    )

    try:
        _, trending_plain = snapshot_briefing_parts(snapshot)
        draft = await asyncio.to_thread(brain.draft_briefing, _strip_html(rankings), trending_plain)
        if draft:
            draft = f"{draft}{stale_block}"
            if cache_key:
                await asyncio.to_thread(db.save_briefing_cache, cache_key, draft)
            return draft
    except Exception as exc:  # noqa: BLE001
        logger.warning("Briefing sin pulir (%s)", exc)

    age = snapshot_age_hours(snapshot)
    freshness = f" (datos hace {age:.1f} h)" if age is not None else ""
    fallback = f"☀️ <b>Briefing de hoy</b>{freshness}\n\n{rankings}\n\n{trending}{stale_block}"
    if cache_key:
        await asyncio.to_thread(db.save_briefing_cache, cache_key, fallback)
    return fallback


async def build_weekly_digest_text() -> str:
    """Resumen semanal determinista (0 tokens): podio actual + cambios de los últimos 7 días."""
    snapshot, changes = await asyncio.gather(
        load_snapshot(),
        asyncio.to_thread(db.get_changes, 7),
    )
    lines = ["🗓 <b>Resumen Semanal del Ranking IA</b>"]
    if isinstance(snapshot, dict) and snapshot.get("generated_at"):
        lines.append(f"🕒 <i>Corte: {escape_html(str(snapshot['generated_at'])[:16].replace('T', ' '))} UTC</i>")

    if changes:
        lines.append(f"\n📌 <b>Movimientos destacados de la semana ({len(changes)}):</b>")
        for ch in changes[:6]:
            ts = str(ch.get("detected_at", ""))[:10]
            lines.append(f"• <code>{escape_html(ts)}</code> — {escape_html(str(ch.get('summary', ''))[:220])}")
    else:
        lines.append("\n🧘 <i>Semana tranquila: sin cambios importantes que superaran el umbral de alerta.</i>")

    sources = (snapshot or {}).get("sources") or {}
    arena_models = (sources.get("arena") or {}).get("models") or []
    top_text = sorted(
        [m for m in arena_models if m.get("category") in ("Text", None)],
        key=lambda m: m.get("rank", 999),
    )[:5]
    if top_text:
        lines.append("\n🏆 <b>Top 5 General (LMSYS Arena):</b>")
        for m in top_text:
            lines.append(f"  {m['rank']}. <b>{escape_html(m['model'])}</b> — <code>{m.get('score')}</code> elo")

    top_code = sorted(
        [m for m in arena_models if m.get("category") == "Code"],
        key=lambda m: m.get("rank", 999),
    )[:3]
    if top_code:
        lines.append("\n💻 <b>Top 3 Coding (Arena):</b>")
        for m in top_code:
            lines.append(f"  {m['rank']}. <b>{escape_html(m['model'])}</b> — <code>{m.get('score')}</code> elo")

    design_models = sorted((sources.get("design") or {}).get("models") or [], key=lambda m: m.get("rank", 999))[:3]
    if design_models:
        lines.append("\n🎨 <b>Top 3 Design Arena:</b>")
        for m in design_models:
            lines.append(f"  {m['rank']}. <b>{escape_html(m['model'])}</b> — <code>{m.get('score')}</code>")

    or_models = sorted((sources.get("openrouter") or {}).get("models") or [], key=lambda m: m.get("rank", 999))[:3]
    if or_models:
        lines.append("\n⚡ <b>Top 3 Uso OpenRouter:</b>")
        for m in or_models:
            lines.append(f"  {m['rank']}. <b>{escape_html(m['model'])}</b>")

    stale_note = render_stale_warning(snapshot)
    if stale_note:
        lines.append(f"\n{stale_note}")
    lines.append("\n💡 <i>Usa /seguir &lt;modelo&gt; para recibir alertas personalizadas o /menu para explorar todo.</i>")
    return "\n".join(lines)


async def semanal_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Comando: resumen semanal inmediato (0 cuota)."""
    text = await build_weekly_digest_text()
    await send_html(context.bot, update.effective_chat.id, text, reply_markup=build_main_keyboard())


async def hoy(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Comando: briefing inmediato cacheado de rankings + tendencias."""
    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action="typing")
    try:
        text = await build_hoy_text()
    except Exception as exc:  # noqa: BLE001
        logger.error("Error construyendo /hoy: %s", exc, exc_info=True)
        text = "⚠️ No pude construir el briefing ahora mismo. Inténtalo en unos minutos."
    await send_html(context.bot, update.effective_chat.id, text, reply_markup=build_main_keyboard())


async def _deliver_scheduled_brief(bot, text: str, kind: str = "briefing") -> int:
    """Envía un briefing programado respetando el fusible global. Devuelve destinos entregados."""
    if not await asyncio.to_thread(try_acquire_send_slot, db, kind):
        logger.warning("🧯 Fusible de envíos alcanzado: se omite el %s programado.", kind)
        if ADMIN_CHAT_ID and await asyncio.to_thread(claim_breaker_warning, db):
            delivered_warning = False
            try:
                delivered_warning = await send_html(bot, ADMIN_CHAT_ID, breaker_warning_text(kind))
            except Exception as exc:  # noqa: BLE001
                logger.error("No se pudo avisar al admin del fusible: %s", exc)
            if not delivered_warning:
                await asyncio.to_thread(release_breaker_warning, db)
        return 0

    delivered = 0
    channel_ok = False
    if PUBLIC_CHANNEL_ID:
        try:
            channel_ok = await send_html(bot, PUBLIC_CHANNEL_ID, text)
            delivered += int(channel_ok)
        except Exception as exc:  # noqa: BLE001
            logger.error("No se pudo enviar briefing al canal público %s: %s", PUBLIC_CHANNEL_ID, exc)

    subs = await asyncio.to_thread(db.list_subscribers_with_prefs)
    if not subs and (not PUBLIC_CHANNEL_ID or not channel_ok) and ADMIN_CHAT_ID:
        subs = [{"chat_id": str(ADMIN_CHAT_ID), "preferences": {"daily_brief": True}}]

    for idx, sub in enumerate(subs):
        if not (sub.get("preferences") or {}).get("daily_brief", True):
            continue
        cid = sub["chat_id"]
        try:
            target: int | str = int(cid) if str(cid).lstrip("-").isdigit() else str(cid)
            if await send_html(bot, target, text):
                delivered += 1
        except Exception as exc:  # noqa: BLE001
            if any(t in str(exc).lower() for t in ("forbidden", "bot was blocked", "chat not found")):
                await asyncio.to_thread(db.remove_subscriber, cid)
            else:
                logger.error("No se pudo enviar el briefing a %s: %s", cid, exc)
        if idx + 1 < len(subs):
            await asyncio.sleep(0.05)

    if delivered == 0:
        # Nada llegó a nadie: no consumir cupo del fusible por un intento vacío.
        await asyncio.to_thread(release_send_slot, db, kind)
    return delivered


async def daily_briefing(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Job diario: envía el briefing al canal público y a suscriptores que lo tengan activo."""
    logger.info("☀️ [Job] Enviando briefing diario...")
    try:
        text = await build_hoy_text()
    except Exception as exc:  # noqa: BLE001
        logger.error("Briefing diario falló: %s", exc, exc_info=True)
        return
    await _deliver_scheduled_brief(context.bot, text)


async def weekly_digest(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Job dominical: envía el resumen semanal aunque haya sido una semana sin alertas."""
    logger.info("🗓 [Job] Enviando resumen semanal...")
    try:
        text = await build_weekly_digest_text()
    except Exception as exc:  # noqa: BLE001
        logger.error("Resumen semanal falló: %s", exc, exc_info=True)
        return
    await _deliver_scheduled_brief(context.bot, text, kind="weekly")


# --------------------------------------------------------- callbacks de botones


async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Atiende pulsaciones del teclado interactivo (0 llamadas a LLM salvo /hoy no cacheado)."""
    query = update.callback_query
    if not query:
        return
    await query.answer()
    data = query.data or ""
    chat_id = query.message.chat_id if query.message else update.effective_chat.id

    if data == "view:menu":
        await query.edit_message_text(
            "🧭 <b>Explorador Rápido de Rankings IA</b>\nElige una vista:",
            parse_mode="HTML",
            reply_markup=build_main_keyboard(),
        )
        return

    if data == "prefs:open":
        prefs = await asyncio.to_thread(db.get_subscriber_prefs, chat_id)
        await query.edit_message_text(
            _format_prefs_header(
                prefs,
                "🔔 <b>Preferencias de Notificaciones</b>\nSelecciona qué alertas deseas recibir:",
            ),
            parse_mode="HTML",
            reply_markup=build_prefs_keyboard(prefs),
        )
        return

    if data.startswith("prefs:alerts:"):
        mode = data.split(":", 2)[2]
        if mode in ("all", "top1", "coding", "watched", "none"):
            prefs = await asyncio.to_thread(db.set_subscriber_prefs, chat_id, {"alerts": mode})
            await query.edit_message_text(
                _format_prefs_header(
                    prefs,
                    f"✅ Preferencia de alertas actualizada a: <b>{escape_html(mode)}</b>",
                ),
                parse_mode="HTML",
                reply_markup=build_prefs_keyboard(prefs),
            )
        return

    if data == "prefs:toggle_brief":
        cur = await asyncio.to_thread(db.get_subscriber_prefs, chat_id)
        prefs = await asyncio.to_thread(
            db.set_subscriber_prefs, chat_id, {"daily_brief": not bool(cur.get("daily_brief", True))}
        )
        await query.edit_message_text(
            _format_prefs_header(prefs, "☀️ Preferencia de briefing matutino actualizada:"),
            parse_mode="HTML",
            reply_markup=build_prefs_keyboard(prefs),
        )
        return

    if data == "view:hoy":
        text = await build_hoy_text()
        await send_html(context.bot, chat_id, text, reply_markup=build_main_keyboard())
        return

    if data == "view:chart":
        snapshot = await load_snapshot()
        arena_models = [
            m
            for m in (((snapshot or {}).get("sources") or {}).get("arena") or {}).get("models", [])
            if m.get("category") in ("Text", None)
        ]
        url = build_quickchart_url(arena_models, title="LMSYS Arena · Top IA General (ELO)")
        if url:
            caption = _build_chart_caption(arena_models, (snapshot or {}).get("generated_at"))
            try:
                await context.bot.send_photo(
                    chat_id=chat_id,
                    photo=url,
                    caption=caption,
                    parse_mode="HTML",
                    reply_markup=build_main_keyboard(),
                )
                return
            except Exception:  # noqa: BLE001
                await send_html(
                    context.bot,
                    chat_id,
                    f"{caption}\n\n🔗 <a href=\"{escape_html(url)}\">Abrir gráfica completa</a>",
                    reply_markup=build_main_keyboard(),
                )
                return
        await send_html(context.bot, chat_id, "⚠️ Gráfica no disponible en este momento.", reply_markup=build_main_keyboard())
        return

    if data.startswith("view:"):
        view = data.split(":", 1)[1]
        snapshot = await load_snapshot()
        card = render_category_card(snapshot, view)
        await query.edit_message_text(
            sanitize_telegram_html(card),
            parse_mode="HTML",
            reply_markup=build_main_keyboard(),
        )


# --------------------------------------------------------- modo inline (@bot)


async def handle_inline_query(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Permite compartir rankings en cualquier chat/grupo escribiendo @bot <modelo> (0 tokens)."""
    if not update.inline_query:
        return
    q = (update.inline_query.query or "").strip()
    snapshot = await load_snapshot()
    articles: list[InlineQueryResultArticle] = []

    if not q:
        presets = [
            ("general", "🏆 Top 10 IA General (LMSYS Arena)", "Clasificación ELO actual de modelos de texto"),
            ("coding", "💻 Top IA para Programación & UI", "Líderes en Arena Coding/WebDev y Design Arena"),
            ("openrouter", "⚡ Top Uso Real en OpenRouter", "Modelos con más tokens procesados esta semana"),
            ("free", "🆓 Mejores Modelos con API Gratis", "Modelos $0 y mejor relación Calidad/Precio"),
        ]
        for key, title, desc in presets:
            html_card = render_category_card(snapshot, key)
            articles.append(
                InlineQueryResultArticle(
                    id=f"preset-{key}",
                    title=title,
                    description=desc,
                    input_message_content=InputTextMessageContent(html_card, parse_mode="HTML"),
                )
            )
    else:
        for item in search_models(snapshot, q, limit=10):
            card = render_model_card_html(item)
            top_app = item["appearances"][0] if item.get("appearances") else {}
            desc = f"Mejor puesto: #{item['best_rank']} ({top_app.get('source', '')})"
            articles.append(
                InlineQueryResultArticle(
                    id=str(uuid4()),
                    title=f"🤖 {item['model']}",
                    description=desc,
                    input_message_content=InputTextMessageContent(card, parse_mode="HTML"),
                )
            )

    await update.inline_query.answer(articles, cache_time=120, is_personal=False)


# ------------------------------------------------------------------ chat libre


async def olvidar_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Elimina el historial conversacional de este chat, también en grupos."""
    if not update.effective_chat or not update.message:
        return
    owner_id = update.effective_user.id if update.effective_user else update.effective_chat.id
    await asyncio.to_thread(db.clear_chat_history, str(owner_id))
    await update.message.reply_text(
        "🧹 He borrado el historial de conversación de este chat. Puedes empezar de nuevo.",
        reply_markup=build_main_keyboard(),
    )


async def _answer_open_query(update: Update, context: ContextTypes.DEFAULT_TYPE, user_text: str) -> None:
    """Pipeline compartido de chat abierto: rate limit → presupuesto → Multi-LLM."""
    user_id = update.effective_user.id if update.effective_user else update.effective_chat.id

    allowed = await asyncio.to_thread(
        db.consume_limit, f"chat:{user_id}", USER_RATE_LIMIT, 3600
    )
    if not allowed:
        await update.message.reply_text(
            f"⏳ Alcanzaste el límite gratuito de {USER_RATE_LIMIT} consultas abiertas por hora.\n"
            "💡 Puedes seguir usando sin límite los botones instantáneos de <b>/menu</b>, <b>/buscar</b> y <b>/hoy</b>.",
            parse_mode="HTML",
            reply_markup=build_main_keyboard(),
        )
        return

    if budget_remaining() <= 0:
        await update.message.reply_text(
            "⏳ Se agotó la cuota diaria compartida de chat libre.\n"
            "Sigue consultando todos los rankings gratis y al instante con <b>/menu</b> o <b>/buscar</b>.",
            parse_mode="HTML",
            reply_markup=build_main_keyboard(),
        )
        return

    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action="typing")

    try:
        # Busca en vivo y carga el snapshot/historial concurrentemente para no retrasar innecesariamente el chat.
        conversation_id = str(user_id)
        snapshot, web_result, history = await asyncio.gather(
            load_snapshot(),
            asyncio.to_thread(search_live_web, user_text, db),
            asyncio.to_thread(db.get_chat_history, conversation_id, 8),
        )
        context_data = build_context(snapshot)
        response = await asyncio.to_thread(
            brain.generate_response,
            user_text,
            context_data,
            history,
            web_result.get("sources", []),
            web_result.get("status", "unavailable"),
            web_result.get("searched_at"),
            snapshot=snapshot,
        )
        if not response:
            response = "No pude generar una respuesta ahora mismo. Prueba con /menu para ver los rankings directos."

        await asyncio.to_thread(db.add_chat_message, conversation_id, "user", user_text)
        await asyncio.to_thread(db.add_chat_message, conversation_id, "assistant", response)
        await send_html(context.bot, update.effective_chat.id, response)

    except Exception as e:
        logger.error("Error en chat: %s", e, exc_info=True)
        await update.message.reply_text(
            f"Tuve un contratiempo técnico procesando la consulta. [<code>{escape_html(str(e)[:90])}</code>]",
            parse_mode="HTML",
        )


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Preguntas abiertas en lenguaje natural: rate limit → presupuesto → Multi-LLM."""
    if not update.message or not update.message.text:
        return
    await _answer_open_query(update, context, update.message.text)


async def handle_voice_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Notas de voz y archivos de audio: transcribe y responde con el mismo pipeline de chat."""
    message = update.message
    if message is None:
        return
    media = message.voice or message.audio
    if media is None:
        return
    if not transcription_available():
        await message.reply_text(
            "🎙️ Aún no tengo configurada la transcripción de audio en este despliegue "
            "(falta <code>GROQ_API_KEY</code> o <code>GEMINI_API_KEY</code>). "
            "Mientras tanto, escríbeme tu consulta como texto.",
            parse_mode="HTML",
        )
        return

    file_size = getattr(media, "file_size", None) or 0
    if file_size > MAX_AUDIO_BYTES:
        await message.reply_text(
            "🎙️ El audio es demasiado grande (el límite son ~25 MB / 20 minutos). "
            "Envía una nota más corta, por favor."
        )
        return

    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action="typing")
    try:
        tg_file = await context.bot.get_file(media.file_id)
        buffer = await tg_file.download_as_bytearray()
        audio_bytes = bytes(buffer)
    except Exception as e:  # noqa: BLE001
        logger.error("No se pudo descargar el audio de Telegram: %s", e, exc_info=True)
        await message.reply_text(
            "No pude descargar el audio desde Telegram. ¿Puedes intentarlo de nuevo?"
        )
        return

    is_voice = message.voice is not None
    filename = "voice.ogg" if is_voice else (getattr(media, "file_name", None) or "audio.mp3")
    mime_type = getattr(media, "mime_type", None) or ("audio/ogg" if is_voice else "audio/mpeg")
    try:
        transcript = await asyncio.to_thread(transcribe_audio, audio_bytes, filename, mime_type)
    except AudioTooLargeError:
        await message.reply_text("🎙️ El audio supera el límite permitido (~25 MB). Envía uno más corto.")
        return
    except Exception as e:  # noqa: BLE001
        logger.error("Error inesperado transcribiendo audio: %s", e, exc_info=True)
        transcript = None

    if not transcript:
        await message.reply_text(
            "🎙️ No pude entender el audio (¿inaudible, silencioso o idioma no soportado?). "
            "Inténtalo de nuevo o escríbeme la consulta."
        )
        return

    preview = transcript if len(transcript) <= 300 else transcript[:300].rstrip() + "…"
    await message.reply_text(f"🎙️ Entendí: <i>{escape_html(preview)}</i>", parse_mode="HTML")
    await _answer_open_query(update, context, transcript)


# ------------------------------------------------------------- error handler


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
    # Señal compartida para que el dashboard y el job failover detecten el worker separado.
    await asyncio.to_thread(db.set_state, "bot_heartbeat", now_str)
    logger.debug("💓 Heartbeat — Bot activo a las %s UTC", now_str)


async def periodic_update(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Job principal: revisa rankings + tendencias cada UPDATE_INTERVAL_MINUTES (60 min por defecto)."""
    logger.info("🔄 [Job] Iniciando revisión periódica (%d min)...", UPDATE_INTERVAL_MINUTES)
    try:
        result = await get_updater(context.bot).check_and_update(force=False)
        if result["changes_detected"]:
            logger.info("📣 [Job] Cambios detectados y notificados")
        else:
            logger.info("✅ [Job] %s", result.get("message", "Verificación completada"))
    except Exception as e:
        logger.error("❌ [Job] Error en actualización periódica: %s", e, exc_info=True)


async def post_init(application) -> None:
    """Registra comandos visibles y jobs periódicos tras inicializar el bot."""
    application.bot_data["start_time"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    RUNTIME_STATE["bot_polling_active"] = True
    RUNTIME_STATE["last_heartbeat"] = utc_now_iso()
    await asyncio.to_thread(db.set_state, "bot_heartbeat", RUNTIME_STATE["last_heartbeat"])
    if ADMIN_CHAT_ID:
        await asyncio.to_thread(db.ensure_subscriber, ADMIN_CHAT_ID)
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

    update_seconds = max(60, UPDATE_INTERVAL_MINUTES * 60)
    application.job_queue.run_repeating(self_ping, interval=300, first=30, name="self_ping")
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
        "✅ Jobs registrados: self_ping (5 min), heartbeat (1 min), "
        "periodic_update (%d min), daily_briefing (%02d:00 UTC), weekly_digest (domingos %02d:15 UTC)",
        UPDATE_INTERVAL_MINUTES,
        DAILY_BRIEF_HOUR,
        DAILY_BRIEF_HOUR,
    )


# ---------------------------------------------------------------- entry point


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


if __name__ == "__main__":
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
    elif not TELEGRAM_TOKEN:
        logger.error("❌ Falta TELEGRAM_TOKEN para el modo bot; el modo web puede ejecutarse sin bot.")
        if flask_thread:
            flask_thread.join()
        else:
            raise SystemExit(1)
    else:
        # Playwright solo se prepara en el worker que actualiza las fuentes.
        chromium_thread = threading.Thread(target=ensure_chromium, name="ChromiumSetup", daemon=True)
        chromium_thread.start()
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

        application.add_handler(CommandHandler("start", start))
        application.add_handler(CommandHandler("menu", menu_cmd))
        application.add_handler(CommandHandler("subscribe", subscribe))
        application.add_handler(CommandHandler("alertas", alertas_cmd))
        application.add_handler(CommandHandler("seguir", seguir_cmd))
        application.add_handler(CommandHandler("dejar", dejar_cmd))
        application.add_handler(CommandHandler("unsubscribe", unsubscribe))
        application.add_handler(CommandHandler("buscar", buscar_cmd))
        application.add_handler(CommandHandler("semanal", semanal_cmd))
        application.add_handler(CommandHandler("chart", chart_cmd))
        application.add_handler(CommandHandler("status", status))
        application.add_handler(CommandHandler("testalerta", test_alerta))
        application.add_handler(CommandHandler("forceupdate", force_update))
        application.add_handler(CommandHandler("hoy", hoy))
        application.add_handler(CommandHandler("olvidar", olvidar_cmd))
        application.add_handler(CallbackQueryHandler(handle_callback))
        application.add_handler(InlineQueryHandler(handle_inline_query))
        application.add_handler(MessageHandler(filters.TEXT & (~filters.COMMAND), handle_message))
        application.add_handler(MessageHandler(filters.VOICE | filters.AUDIO, handle_voice_message))
        application.add_error_handler(error_handler)

        logger.info("🤖 Bot y Dashboard Web iniciados. Polling resiliente activado...")

        application.run_polling(
            drop_pending_updates=True,
            poll_interval=1.0,
            timeout=30,
            allowed_updates=Update.ALL_TYPES,
        )
