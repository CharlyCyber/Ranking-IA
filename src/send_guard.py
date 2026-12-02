"""Salvaguardas operativas independientes de la lógica de alertas.

- **Fusible de envíos** (``try_acquire_send_slot``): como máximo
  ``MAX_BROADCASTS_PER_DAY`` envíos automáticos (alertas + briefings) en una
  ventana móvil de 24 h. Cada envío es *lógico*: un mismo mensaje a todos los
  destinatarios cuenta como 1. Es defensa en profundidad: si un bug futuro en el
  detector, el cooldown o el failover intenta enviar en bucle, el daño queda
  acotado a N envíos en vez de decenas. El estado vive en ``app_state``
  (SQLite/Turso), así que sobrevive a reinicios cuando Turso está configurado.
  Límites conocidos (best-effort): la reserva es atómica dentro del proceso
  (lock), no entre procesos distintos; y si la BD falla se permite el envío
  (fail-open) para que un fallo de BD no deje el bot mudo.
- **Aviso único al admin** cuando el fusible salta (una vez por ventana; se
  reserva antes de enviar y se libera si la entrega falla).
- **Fuentes caídas** (``stale_source_warnings``): señala en el briefing las
  fuentes que llevan ``STALE_ALERT_DAYS`` o más días sin datos válidos, para
  que un fallo silencioso no pase semanas sin detectarse.
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta, timezone

import src.config as cfg
from src.html_utils import escape_html

logger = logging.getLogger(__name__)

SEND_LOG_KEY = "send_guard_log"
BREAKER_WARNED_KEY = "send_guard_breaker_warned_at"
WINDOW = timedelta(hours=24)

# Serializa las secuencias leer-modificar-escribir del estado del fusible dentro del
# proceso (el job horario y los briefings corren en hilos distintos vía to_thread).
_STATE_LOCK = threading.Lock()

SOURCE_LABELS = {
    "arena": "LMArena",
    "openrouter": "OpenRouter (ranking de uso)",
    "github": "GitHub",
    "hackernews": "Hacker News",
    "huggingface": "Hugging Face",
}


# Fuentes retiradas a propósito: un snapshot antiguo (p. ej. en Turso) puede traerlas
# como "stale" hasta la siguiente actualización; no son fuentes caídas.
RETIRED_SOURCES = frozenset({"design"})


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_ts(value) -> datetime | None:
    if not value or str(value) in ("None", "null"):
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _recent_log(db, now: datetime) -> list[dict]:
    raw = db.get_state(SEND_LOG_KEY)
    entries = raw if isinstance(raw, list) else []
    recent = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        ts = _parse_ts(entry.get("at"))
        if ts and now - ts < WINDOW:
            recent.append(entry)
    return recent


def sends_in_window(db, now: datetime | None = None) -> int:
    """Envíos automáticos registrados en las últimas 24 h."""
    try:
        return len(_recent_log(db, now or _now()))
    except Exception:  # noqa: BLE001
        return 0


def try_acquire_send_slot(db, kind: str, now: datetime | None = None) -> bool:
    """Reserva un hueco de envío. False si el fusible diario está agotado.

    Si la base de datos falla, se permite el envío (fail-open): el fusible es una
    red de seguridad y no debe convertir un fallo de BD en un bot mudo.
    """
    now = now or _now()
    limit = int(getattr(cfg, "MAX_BROADCASTS_PER_DAY", 5))
    try:
        with _STATE_LOCK:
            recent = _recent_log(db, now)
            if len(recent) >= limit:
                logger.warning(
                    "🧯 Fusible de envíos: %d/%d en 24 h; se omite envío '%s'.", len(recent), limit, kind
                )
                return False
            recent.append({"at": now.isoformat(), "kind": kind})
            db.set_state(SEND_LOG_KEY, recent)
            return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("Fusible de envíos sin estado (%s); se permite el envío.", exc)
        return True


def release_send_slot(db, kind: str, now: datetime | None = None) -> None:
    """Devuelve el hueco más reciente de ``kind`` (el envío no llegó a nadie)."""
    now = now or _now()
    try:
        with _STATE_LOCK:
            recent = _recent_log(db, now)
            for idx in range(len(recent) - 1, -1, -1):
                if recent[idx].get("kind") == kind:
                    del recent[idx]
                    db.set_state(SEND_LOG_KEY, recent)
                    return
    except Exception as exc:  # noqa: BLE001
        logger.warning("No se pudo liberar el hueco del fusible: %s", exc)


def claim_breaker_warning(db, now: datetime | None = None) -> bool:
    """Reserva atómicamente el aviso al admin (uno por ventana de 24 h).

    True = este llamador debe enviar el aviso. Si la entrega falla, llamar a
    ``release_breaker_warning`` para que el siguiente intento pueda avisar.
    """
    now = now or _now()
    try:
        with _STATE_LOCK:
            last = _parse_ts(db.get_state(BREAKER_WARNED_KEY))
            if last is not None and now - last < WINDOW:
                return False
            db.set_state(BREAKER_WARNED_KEY, now.isoformat())
            return True
    except Exception:  # noqa: BLE001
        return True


def release_breaker_warning(db) -> None:
    """Anula la reserva del aviso al admin tras una entrega fallida."""
    try:
        with _STATE_LOCK:
            db.set_state(BREAKER_WARNED_KEY, "")
    except Exception as exc:  # noqa: BLE001
        logger.warning("No se pudo liberar la reserva del aviso del fusible: %s", exc)


def breaker_warning_text(kind: str) -> str:
    limit = int(getattr(cfg, "MAX_BROADCASTS_PER_DAY", 5))
    return (
        "🧯 <b>Fusible de envíos activado</b>\n\n"
        f"El bot ya hizo {limit} envíos automáticos en las últimas 24 h y ha bloqueado "
        f"un envío más (<code>{escape_html(kind)}</code>). Esto suele indicar un bug o una "
        "racha anómala de cambios. Los cambios se siguen guardando y aparecen en /hoy.\n\n"
        "<i>Revisa los logs. El límite se ajusta con MAX_BROADCASTS_PER_DAY. "
        "No volverás a recibir este aviso en 24 h.</i>"
    )


def stale_source_warnings(
    snapshot: dict | None,
    min_days: int | None = None,
    now: datetime | None = None,
) -> list[tuple[str, int]]:
    """Fuentes sin datos válidos desde hace ``min_days`` días o más: ``[(fuente, días)]``."""
    if not isinstance(snapshot, dict):
        return []
    sources = snapshot.get("sources")
    if not isinstance(sources, dict):
        return []
    now = now or _now()
    threshold = int(min_days if min_days is not None else getattr(cfg, "STALE_ALERT_DAYS", 3))
    out: list[tuple[str, int]] = []
    for name, payload in sources.items():
        if name in RETIRED_SOURCES:
            continue
        if not isinstance(payload, dict) or payload.get("status") not in ("stale", "error"):
            continue
        since = _parse_ts(payload.get("stale_since")) or _parse_ts(payload.get("last_successful_fetch_at"))
        if since is None:
            continue
        days = (now - since).days
        if days >= threshold:
            out.append((str(name), days))
    out.sort(key=lambda item: item[1], reverse=True)
    return out


def render_stale_warning(snapshot: dict | None, min_days: int | None = None) -> str:
    """Bloque HTML para el briefing; cadena vacía si todas las fuentes están sanas."""
    items = stale_source_warnings(snapshot, min_days=min_days)
    if not items:
        return ""
    parts = [
        f"{escape_html(SOURCE_LABELS.get(name, name))} ({days} día{'s' if days != 1 else ''})"
        for name, days in items
    ]
    return (
        "⚠️ <b>Fuentes sin datos nuevos:</b> "
        + ", ".join(parts)
        + ". <i>Lo que se muestra de ellas puede estar desactualizado.</i>"
    )
