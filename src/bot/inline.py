"""Modo inline (@bot <modelo>) para compartir fichas en cualquier chat.
"""

import logging
from uuid import uuid4

from telegram import (
    InlineQueryResultArticle,
    InputTextMessageContent,
    Update,
)
from telegram.ext import (
    ContextTypes,
)

from src.bot import common
from src.insights import (
    aa_models,
    render_category_card,
    render_model_card_html,
    search_models,
)

logger = logging.getLogger(__name__)


async def handle_inline_query(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Permite compartir rankings en cualquier chat/grupo escribiendo @bot <modelo> (0 tokens)."""
    if not update.inline_query:
        return
    q = (update.inline_query.query or "").strip()
    snapshot = await common.load_snapshot()
    articles: list[InlineQueryResultArticle] = []

    if not q:
        presets = [
            ("general", "🏆 Top 10 IA General (LMSYS Arena)", "Clasificación ELO actual de modelos de texto"),
            ("coding", "💻 Top IA para Programación & UI", "Líderes en Arena Coding y WebDev"),
            ("openrouter", "⚡ Top Uso Real en OpenRouter", "Modelos con más tokens procesados esta semana"),
            ("free", "🆓 Mejores Modelos con API Gratis", "Modelos $0 y mejor relación Calidad/Precio"),
        ]
        if aa_models(snapshot, limit=1):
            presets.insert(
                1, ("intelligence", "🧠 Top Inteligencia (Artificial Analysis)", "Índice 0-100, velocidad y precio")
            )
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
            apps = item.get("appearances") or []
            top_app = min(apps, key=lambda a: a.get("rank") or 999) if apps else {}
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
