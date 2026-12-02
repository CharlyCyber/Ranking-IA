"""Clasificación de errores de Telegram compartida por el updater y el bot.

Módulo neutro (sin dependencias del proyecto) para evitar el ciclo
``src.bot.common`` → ``src.updater``.
"""

# Chat que ya no puede recibir mensajes: bloqueó el bot, no existe o la cuenta se borró
# ("user is deactivated"). Reintentar en texto plano no sirve: hay que dar de baja.
UNREACHABLE_MARKERS = ("forbidden", "bot was blocked", "chat not found", "deactivated")


def is_unreachable_chat_error(exc: BaseException) -> bool:
    """True si el error indica que el chat es inalcanzable de forma permanente."""
    return any(t in str(exc).lower() for t in UNREACHABLE_MARKERS)
