"""Teclados inline (menú principal y preferencias de alertas).
"""

import logging

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    WebAppInfo,
)

import src.config as cfg
from src.config import (
    PUBLIC_URL,
)
from src.html_utils import (
    escape_html,
)

logger = logging.getLogger(__name__)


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
    if cfg.ARTIFICIAL_ANALYSIS_API_KEY:  # solo si la fuente opcional está activa
        rows.insert(1, [InlineKeyboardButton("🧠 Inteligencia · Velocidad · Precio", callback_data="view:intelligence")])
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
