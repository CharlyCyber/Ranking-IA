"""Callbacks de los botones inline.
"""

import asyncio
import logging

from telegram import (
    Update,
)
from telegram.ext import (
    ContextTypes,
)

from src.bot import common
from src.bot.briefings import build_hoy_text
from src.bot.commands import _build_chart_caption
from src.bot.keyboards import _format_prefs_header, build_main_keyboard, build_prefs_keyboard
from src.html_utils import (
    escape_html,
    sanitize_telegram_html,
)
from src.insights import (
    build_quickchart_url,
    render_category_card,
)

logger = logging.getLogger(__name__)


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
        prefs = await asyncio.to_thread(common.db.get_subscriber_prefs, chat_id)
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
            prefs = await asyncio.to_thread(common.db.set_subscriber_prefs, chat_id, {"alerts": mode})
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
        cur = await asyncio.to_thread(common.db.get_subscriber_prefs, chat_id)
        prefs = await asyncio.to_thread(
            common.db.set_subscriber_prefs, chat_id, {"daily_brief": not bool(cur.get("daily_brief", True))}
        )
        await query.edit_message_text(
            _format_prefs_header(prefs, "☀️ Preferencia de briefing matutino actualizada:"),
            parse_mode="HTML",
            reply_markup=build_prefs_keyboard(prefs),
        )
        return

    if data == "view:hoy":
        text = await build_hoy_text()
        await common.send_html(context.bot, chat_id, text, reply_markup=build_main_keyboard())
        return

    if data == "view:chart":
        snapshot = await common.load_snapshot()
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
                await common.send_html(
                    context.bot,
                    chat_id,
                    f"{caption}\n\n🔗 <a href=\"{escape_html(url)}\">Abrir gráfica completa</a>",
                    reply_markup=build_main_keyboard(),
                )
                return
        await common.send_html(context.bot, chat_id, "⚠️ Gráfica no disponible en este momento.", reply_markup=build_main_keyboard())
        return

    if data.startswith("view:"):
        view = data.split(":", 1)[1]
        snapshot = await common.load_snapshot()
        card = render_category_card(snapshot, view)
        await query.edit_message_text(
            sanitize_telegram_html(card),
            parse_mode="HTML",
            reply_markup=build_main_keyboard(),
        )
