"""Chat libre: preguntas abiertas, notas de voz/audio y /olvidar.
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
from src.bot.keyboards import build_main_keyboard
from src.brain import (
    budget_remaining,
    build_context,
)
from src.config import (
    USER_RATE_LIMIT,
)
from src.html_utils import (
    escape_html,
)
from src.live_search import search_live_web
from src.transcriber import (
    MAX_AUDIO_BYTES,
    AudioTooLargeError,
    transcribe_audio,
    transcription_available,
)

logger = logging.getLogger(__name__)


async def olvidar_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Elimina el historial conversacional de este chat, también en grupos."""
    if not update.effective_chat or not update.message:
        return
    owner_id = update.effective_user.id if update.effective_user else update.effective_chat.id
    await asyncio.to_thread(common.db.clear_chat_history, str(owner_id))
    await update.message.reply_text(
        "🧹 He borrado el historial de conversación de este chat. Puedes empezar de nuevo.",
        reply_markup=build_main_keyboard(),
    )


async def _answer_open_query(update: Update, context: ContextTypes.DEFAULT_TYPE, user_text: str) -> None:
    """Pipeline compartido de chat abierto: rate limit → presupuesto → Multi-LLM."""
    user_id = update.effective_user.id if update.effective_user else update.effective_chat.id

    allowed = await asyncio.to_thread(
        common.db.consume_limit, f"chat:{user_id}", USER_RATE_LIMIT, 3600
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
            common.load_snapshot(),
            asyncio.to_thread(search_live_web, user_text, common.db),
            asyncio.to_thread(common.db.get_chat_history, conversation_id, 8),
        )
        context_data = build_context(snapshot)
        response = await asyncio.to_thread(
            common.brain.generate_response,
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

        await asyncio.to_thread(common.db.add_chat_message, conversation_id, "user", user_text)
        await asyncio.to_thread(common.db.add_chat_message, conversation_id, "assistant", response)
        await common.send_html(context.bot, update.effective_chat.id, response)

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
