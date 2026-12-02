"""Estado compartido del bot y utilidades de envío.

Único punto para los singletons (``db``, ``brain``, ``updater``) y helpers de E/S
(``send_html``, ``load_snapshot``). El resto de módulos los usan como
``common.db`` / ``common.send_html(...)``: así un test parchea un solo sitio y
el parche afecta a todo el bot.
"""

import asyncio
import json
import logging
import os

import httpx
from telegram import (
    Update,
)

from src.brain import (
    get_brain,
)
from src.config import (
    ADMIN_CHAT_ID,
    ADMIN_USER_ID,
    DATA_JSON_URL,
)
from src.db import Database, strip_retired_sources
from src.html_utils import (
    split_html_message,
    strip_html,
)
from src.updater import DataUpdater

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


_UNREACHABLE_MARKERS = ("forbidden", "bot was blocked", "chat not found", "user is deactivated")


def is_unreachable_chat_error(exc: BaseException) -> bool:
    """El chat ya no puede recibir mensajes (bloqueó el bot, no existe o cuenta borrada)."""
    return any(t in str(exc).lower() for t in _UNREACHABLE_MARKERS)


async def send_html(bot, chat_id: int | str, text: str, reply_markup=None, *, raise_unreachable: bool = False) -> bool:
    """Envía en HTML sanitizado con fallback a texto plano por chunk.

    Devuelve True solo si todos los fragmentos se entregaron (en HTML o en plano).
    Con ``raise_unreachable=True`` relanza el error si el chat es inalcanzable, para
    que el llamador pueda dar de baja al suscriptor (``is_unreachable_chat_error``).
    """
    chunks = split_message(text)
    all_ok = True
    for idx, chunk in enumerate(chunks):
        markup = reply_markup if idx == len(chunks) - 1 else None
        try:
            await bot.send_message(chat_id=chat_id, text=chunk, parse_mode="HTML", reply_markup=markup)
        except Exception as exc:  # noqa: BLE001
            if raise_unreachable and is_unreachable_chat_error(exc):
                raise  # reintentar en texto plano no sirve: el chat no existe o bloqueó el bot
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
                return strip_retired_sources(data)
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
                        return strip_retired_sources(data)
        except Exception as exc:  # noqa: BLE001
            logger.warning("No se pudo cargar desde respaldo remoto: %s", exc)

    return None
