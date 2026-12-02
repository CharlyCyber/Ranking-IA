"""Comandos de usuario: /start, /menu, suscripción, /alertas, /seguir, /dejar, /buscar y /chart.
"""

import asyncio
import logging

from telegram import (
    Update,
)
from telegram.ext import (
    ContextTypes,
)

import src.config as cfg
from src.bot import common
from src.bot.keyboards import _format_prefs_header, build_main_keyboard, build_prefs_keyboard
from src.config import (
    PUBLIC_CHANNEL_ID,
    TAVILY_API_KEY,
)
from src.html_utils import (
    escape_html,
)
from src.insights import (
    build_quickchart_url,
    render_model_card_html,
    search_models,
)

logger = logging.getLogger(__name__)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Bienvenida + alta como suscriptor + panel interactivo a 0 tokens."""
    chat_id = str(update.effective_chat.id)
    await asyncio.to_thread(common.db.add_subscriber, chat_id)
    channel_line = f"📢 Canal público rápido: <b>{escape_html(PUBLIC_CHANNEL_ID)}</b>\n" if PUBLIC_CHANNEL_ID else ""
    aa_line = "Artificial Analysis, " if cfg.ARTIFICIAL_ANALYSIS_API_KEY else ""
    search_line = (
        "🔎 <b>Búsqueda web:</b> clave configurada; se intenta buscar en cada pregunta abierta.\n"
        if TAVILY_API_KEY
        else "🔎 <b>Búsqueda web:</b> no configurada; responderé con el snapshot disponible.\n"
    )
    await update.message.reply_text(
        "¡Hola! Soy <b>Ranking AI Agent</b> 🏆, herramienta open-source para explorar rankings de IA.\n\n"
        f"📊 <b>Fuentes:</b> LMSYS Arena, {aa_line}OpenRouter, GitHub AI, Hugging Face y HN; revisa la hora del snapshot.\n"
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
    await asyncio.to_thread(common.db.add_subscriber, chat_id)
    prefs = await asyncio.to_thread(common.db.get_subscriber_prefs, chat_id)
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
    prefs = await asyncio.to_thread(common.db.get_subscriber_prefs, chat_id)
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
        watched = await asyncio.to_thread(common.db.get_watched_models, chat_id)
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

    watched = await asyncio.to_thread(common.db.add_watched_model, chat_id, query)
    prefs = await asyncio.to_thread(common.db.get_subscriber_prefs, chat_id)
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
    watched = await asyncio.to_thread(common.db.remove_watched_model, chat_id, query)
    if watched:
        items = ", ".join(f"<code>{escape_html(w)}</code>" for w in watched)
        msg = f"🗑 Actualizado. <b>Sigues vigilando:</b> {items}"
    else:
        msg = "🗑 Lista de modelos seguidos vacía."
    await update.message.reply_text(msg, parse_mode="HTML")


async def unsubscribe(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await asyncio.to_thread(common.db.remove_subscriber, str(update.effective_chat.id))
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
    snapshot = await common.load_snapshot()
    matches = search_models(snapshot, query, limit=4)
    if not matches:
        await update.message.reply_text(
            f"No encontré modelos que coincidan con <b>{escape_html(query[:50])}</b> en el snapshot actual.",
            parse_mode="HTML",
        )
        return
    body = "\n\n──────────────\n\n".join(render_model_card_html(m) for m in matches)
    await common.send_html(context.bot, update.effective_chat.id, body)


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
    snapshot = await common.load_snapshot()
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
