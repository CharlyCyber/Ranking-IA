"""Configuración centralizada: ÚNICA fuente de verdad de variables de entorno y defaults.

Reglas (las comprueba ``tests/test_config_consistency.py``):
- Solo este módulo lee variables de entorno; el resto importa de aquí.
- ``render.yaml`` y el ``Dockerfile`` no repiten los valores por defecto de aquí: un
  cambio de default se hace en un solo sitio.
- ``.env.example`` documenta los mismos defaults que este fichero.
"""

import os
import secrets

from dotenv import load_dotenv

load_dotenv()


def _env_int(name: str, default: int, minimum: int | None = None, maximum: int | None = None) -> int:
    raw = (os.getenv(name) or "").strip()
    try:
        value = int(raw) if raw else default
    except ValueError:
        value = default
    if minimum is not None:
        value = max(minimum, value)
    if maximum is not None:
        value = min(maximum, value)
    return value


def _env_bool(name: str, default: bool = False) -> bool:
    raw = (os.getenv(name) or "").strip().lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


# Versión mostrada en /status y /health (debe coincidir con pyproject.toml).
APP_VERSION = "4.7.0"

TELEGRAM_TOKEN = (os.getenv("TELEGRAM_TOKEN") or "").strip() or None
GEMINI_API_KEY = (os.getenv("GEMINI_API_KEY") or "").strip() or None
GROQ_API_KEY = (os.getenv("GROQ_API_KEY") or "").strip() or None
OPENROUTER_API_KEY = (os.getenv("OPENROUTER_API_KEY") or "").strip() or None
TAVILY_API_KEY = (os.getenv("TAVILY_API_KEY") or "").strip() or None
# Artificial Analysis (opcional): índice de inteligencia, velocidad y precio por modelo.
# API gratuita con clave: 100 peticiones / 24 h compartidas (bot + GitHub Actions), así que
# solo se consulta cada AA_REFRESH_HOURS y entre medias se reutiliza la última captura.
ARTIFICIAL_ANALYSIS_API_KEY = (os.getenv("ARTIFICIAL_ANALYSIS_API_KEY") or "").strip() or None
AA_REFRESH_HOURS = _env_int("AA_REFRESH_HOURS", 6, minimum=1, maximum=48)

# Modelos configurables sin editar código. OpenRouter puede enrutar a un modelo gratuito
# actualmente disponible; mantener una alternativa fija como respaldo.
def _env_csv(name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    values = tuple(item.strip() for item in (os.getenv(name) or "").split(",") if item.strip())
    return values or default


GEMINI_MODELS = _env_csv("GEMINI_MODELS", ("gemini-2.5-flash", "gemini-2.5-flash-lite"))
GROQ_MODELS = _env_csv("GROQ_MODELS", ("llama-3.3-70b-versatile", "llama-3.1-8b-instant"))
# Modelo de Whisper en Groq para transcribir notas de voz / archivos de audio
GROQ_TRANSCRIPTION_MODEL = (os.getenv("GROQ_TRANSCRIPTION_MODEL") or "whisper-large-v3-turbo").strip() or "whisper-large-v3-turbo"
OPENROUTER_FREE_MODELS = _env_csv(
    "OPENROUTER_FREE_MODELS",
    ("openrouter/free", "meta-llama/llama-3.3-70b-instruct:free"),
)

# El CHAT ID del administrador autoriza /forceupdate y recibe alertas técnicas
ADMIN_CHAT_ID = (os.getenv("CHAT_ID") or "").strip() or None
# Identidad del usuario que puede ejecutar comandos administrativos; si se omite, conserva compatibilidad con CHAT_ID.
ADMIN_USER_ID = (os.getenv("ADMIN_USER_ID") or "").strip() or None

# Canal público opcional (ej. @RankingIA_ES) para difusión masiva en 1 sola llamada
PUBLIC_CHANNEL_ID = (os.getenv("PUBLIC_CHANNEL_ID") or "").strip() or None

# URL pública externa. En producción activa el webhook de Telegram y el Mini App;
# Render también la expone como RENDER_EXTERNAL_URL. En Hugging Face Spaces se
# puede inferir de SPACE_HOST si no se define PUBLIC_URL.
_space_host = (os.getenv("SPACE_HOST") or "").strip()
_default_public = f"https://{_space_host}" if _space_host else ""
PUBLIC_URL = (
    os.getenv("PUBLIC_URL") or os.getenv("RENDER_EXTERNAL_URL") or _default_public
).strip().rstrip("/")

# Sin PUBLIC_URL (por ejemplo, ejecución local) se conserva long polling. Con una
# URL pública, Telegram empuja las actualizaciones a /telegram-webhook y el
# proceso no mantiene una conexión de polling que impida que Render Free duerma.
WEBHOOK_MODE = bool(PUBLIC_URL)
# Secreto que Telegram envía en la cabecera de cada petición. Si no se configura,
# se genera al arrancar y se registra junto con el webhook; en Render conviene
# definir WEBHOOK_SECRET para que sea estable entre reinicios.
WEBHOOK_SECRET = (os.getenv("WEBHOOK_SECRET") or "").strip() or secrets.token_urlsafe(32)

# Persistencia gratuita en la nube vía HTTP API de Turso (libSQL). El cron de
# GitHub Actions y el webhook de Render deben usar exactamente la misma base.
TURSO_DATABASE_URL = (os.getenv("TURSO_DATABASE_URL") or "").strip().rstrip("/")
TURSO_AUTH_TOKEN = (os.getenv("TURSO_AUTH_TOKEN") or "").strip()

# URLs oficiales de Ranking (en inglés canónico para evitar roturas por traducciones de UI)
URLS = {
    "arena": "https://arena.ai/leaderboard",
    "arena_mirror_json": "https://raw.githubusercontent.com/Tliens/ai-model-rank/main/data.json",
    "openrouter": "https://openrouter.ai/rankings",
    "openrouter_models_api": "https://openrouter.ai/api/v1/models",
    "artificialanalysis": "https://artificialanalysis.ai/",
    "github": "https://github.com/trending",
    "huggingface": "https://huggingface.co/models?sort=trending",
    "hackernews": "https://news.ycombinator.com/",
}

# Nombre legible de cada fuente (avisos de fuentes caídas, alertas, buscador y citas).
SOURCE_LABELS = {
    "arena": "LMArena",
    "openrouter": "OpenRouter (ranking de uso)",
    "artificialanalysis": "Artificial Analysis",
    "github": "GitHub",
    "hackernews": "Hacker News",
    "huggingface": "Hugging Face",
}

# --- Frecuencia, tendencias, briefing y límites ---
GITHUB_TOKEN = (os.getenv("GITHUB_TOKEN") or "").strip() or None

# URL raw de data/rankings.json en la rama `data` (respaldo remoto automático)
DATA_JSON_URL = (
    os.getenv("DATA_JSON_URL")
    or "https://raw.githubusercontent.com/CharlyCyber/Ranking-IA/data/data/rankings.json"
).strip()

# Intervalo objetivo de revisión en minutos (60 min por defecto; cada fuente puede publicar menos a menudo).
# Revisar cada minuto solo genera spam: los rankings (ELO) y GitHub cambian como máximo cada hora.
UPDATE_INTERVAL_MINUTES = _env_int("UPDATE_INTERVAL_MINUTES", 60, minimum=1, maximum=1440)

# Cooldown de alertas: máximo 1 broadcast cada N horas (digest diario por defecto).
# Los cambios detectados durante el cooldown se guardan y aparecen en /hoy y en el
# briefing diario, sin enviar mensajes intermedios. 0 = avisos instantáneos (ruidoso).
ALERT_COOLDOWN_HOURS = _env_int("ALERT_COOLDOWN_HOURS", 24, minimum=0, maximum=168)

# Fusible global (defensa en profundidad): nunca más de N envíos automáticos
# (alertas + briefings) en 24 h, aunque la lógica de alertas falle. Al alcanzarlo
# se avisa una sola vez al admin y se dejan de enviar mensajes hasta que pase la ventana.
MAX_BROADCASTS_PER_DAY = _env_int("MAX_BROADCASTS_PER_DAY", 5, minimum=1, maximum=100)

# Días sin datos nuevos a partir de los cuales una fuente se señala en el briefing diario.
STALE_ALERT_DAYS = _env_int("STALE_ALERT_DAYS", 3, minimum=1, maximum=60)

# Excepción viral: tamaño solo para repos nuevos; aceleración para repos conocidos.
# Un repo ya notificado no vuelve a saltarse el cooldown durante 24 h.
VIRAL_MIN_STARS = _env_int("VIRAL_MIN_STARS", 10000, minimum=1000)
VIRAL_ACCEL_STARS = _env_int("VIRAL_ACCEL_STARS", 2000, minimum=500)

# all = compatibilidad (web + bot); bot permite escalar el dashboard por separado.
APP_MODE = (os.getenv("APP_MODE") or "all").strip().lower()
if APP_MODE not in {"all", "bot", "web"}:
    APP_MODE = "all"

# Persistencia sin broadcasts intermedios; Actions lo usa para dejar el reporte
# diario como único aviso programado. También está disponible para despliegues locales.
SKIP_TELEGRAM_BROADCAST = _env_bool("SKIP_TELEGRAM_BROADCAST", default=False)

# Desactivar Playwright en contenedores de 512 MB RAM (usa solo APIs + HTTP ligero)
DISABLE_PLAYWRIGHT = _env_bool("DISABLE_PLAYWRIGHT", default=False)

# Chromium ya viene en la imagen Docker (lo fija el Dockerfile): no descargarlo al arrancar.
SKIP_CHROMIUM_INSTALL = _env_bool("SKIP_CHROMIUM_INSTALL", default=False)

# Puerto HTTP: PORT lo inyecta el hosting (Render, Koyeb…); Hugging Face Spaces usa 7860.
_default_port = 7860 if (os.getenv("SPACE_ID") or "").strip() else 5000
HTTP_PORT = _env_int("PORT", _default_port, minimum=1, maximum=65535)

# Hora UTC del briefing diario /hoy (0-23)
DAILY_BRIEF_HOUR = _env_int("DAILY_BRIEF_HOUR", 9, minimum=0, maximum=23)

# Presupuesto global diario compartido por todos los proveedores LLM.
# GEMINI_DAILY_LIMIT se conserva como alias para despliegues antiguos.
LLM_DAILY_LIMIT = _env_int(
    "LLM_DAILY_LIMIT", _env_int("GEMINI_DAILY_LIMIT", 200, minimum=1), minimum=1
)
GEMINI_DAILY_LIMIT = LLM_DAILY_LIMIT

# Consultas de texto libre por usuario y hora
USER_RATE_LIMIT = _env_int("USER_RATE_LIMIT", 10, minimum=1)
# Protección básica por proceso para API pública; en réplicas, complementar con CDN/API gateway.
API_RATE_LIMIT_PER_MINUTE = _env_int("API_RATE_LIMIT_PER_MINUTE", 120, minimum=10)
LIVE_SEARCH_DAILY_LIMIT = _env_int("LIVE_SEARCH_DAILY_LIMIT", 100, minimum=1)


# Fuentes retiradas a propósito (Design Arena, 2026-12). Un snapshot antiguo (Turso,
# rankings.json o el respaldo remoto) puede traerlas hasta la siguiente actualización:
# se eliminan al leerlo para que no aparezcan como "caídas" ni lleguen al LLM.
RETIRED_SOURCES = frozenset({"design"})
