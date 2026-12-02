"""Artificial Analysis (artificialanalysis.ai): índice de inteligencia, velocidad y precio.

Fuente opcional: solo se usa si hay ``ARTIFICIAL_ANALYSIS_API_KEY``; sin clave la
fuente no existe en el snapshot (no cuenta como "caída").

La API gratuita permite 100 peticiones por ventana de 24 h, compartidas por todas las
claves de la organización (aquí: bot de Render + GitHub Actions). Por eso solo se
consulta cada ``AA_REFRESH_HOURS`` (6 h por defecto) y entre medias se reutiliza la
última captura válida: peor caso 2 entornos × 4 refrescos × 2 páginas = 16 peticiones/día.

Atribución obligatoria (términos de la API): toda vista que muestre estos datos
enlaza a https://artificialanalysis.ai/.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import httpx

import src.config as cfg
from src.parsers import ParseError, parse_artificial_analysis

logger = logging.getLogger(__name__)

SOURCE = "artificialanalysis"
LABEL = "Artificial Analysis"
ATTRIBUTION_URL = "https://artificialanalysis.ai/"
API_URL = "https://artificialanalysis.ai/api/v2/language/models/free"
MAX_PAGES = 2  # 200 modelos por página: la cabeza del ranking cabe de sobra


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _parse_ts(value) -> datetime | None:
    try:
        ts = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)


def _reusable(previous: dict | None, now: datetime) -> bool:
    """La captura anterior es válida y tiene menos de AA_REFRESH_HOURS."""
    if not isinstance(previous, dict) or previous.get("status") != "ok" or not previous.get("models"):
        return False
    fetched = _parse_ts(previous.get("fetched_at"))
    return fetched is not None and now - fetched < timedelta(hours=cfg.AA_REFRESH_HOURS)


def _error(msg: str) -> dict:
    return {"status": "error", "error": f"Artificial Analysis: {msg}"[:300]}


async def fetch_artificial_analysis(previous: dict | None = None, now: datetime | None = None) -> dict | None:
    """Devuelve el payload de la fuente, o ``None`` si no hay clave configurada."""
    key = cfg.ARTIFICIAL_ANALYSIS_API_KEY
    if not key:
        return None
    now = now or _utcnow()
    if _reusable(previous, now):
        return {**previous, "cached": True}

    pages: list[dict] = []
    try:
        async with httpx.AsyncClient(
            headers={"x-api-key": key, "Accept": "application/json", "User-Agent": "RankingIA-Bot/1.0"},
            timeout=20,
        ) as client:
            for page in range(1, MAX_PAGES + 1):
                try:
                    resp = await client.get(API_URL, params={"page": page})
                    if resp.status_code == 429 and not pages:
                        return _error("cuota diaria de la API agotada (429)")
                    if resp.status_code in (401, 403):
                        return _error(f"clave inválida o sin acceso al endpoint gratuito ({resp.status_code})")
                    resp.raise_for_status()
                    body = resp.json()
                except (httpx.HTTPError, ValueError) as exc:
                    if pages:  # fallo en la página 2+: la 1.ª basta para el top
                        logger.info("Artificial Analysis página %s omitida: %s", page, exc)
                        break
                    raise
                if not isinstance(body, dict):
                    raise ParseError("respuesta no es un objeto JSON")
                pages.append(body)
                pagination = body.get("pagination")
                if not (isinstance(pagination, dict) and pagination.get("has_more")):
                    break
        models = parse_artificial_analysis(pages)
    except (httpx.HTTPError, ValueError, ParseError) as exc:
        logger.warning("Artificial Analysis no disponible: %s", exc)
        return _error(str(exc))

    return {
        "status": "ok",
        "models": models,
        "fetched_at": now.replace(tzinfo=None).isoformat(),
        "method": "api",
        "attribution": ATTRIBUTION_URL,
    }
