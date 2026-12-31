"""Genera y entrega el briefing diario desde GitHub Actions.

El workflow horario ejecuta este módulo con ``--if-due``. La fecha del último
reporte se guarda en Turso, de modo que el webhook y el cron comparten el mismo
estado y una ejecución repetida no vuelve a enviar el mismo briefing.
"""

import argparse
import asyncio
import json
import logging
from datetime import datetime, timezone

from src.config import DAILY_BRIEF_HOUR, TELEGRAM_TOKEN

logger = logging.getLogger(__name__)

REPORT_DATE_KEY = "last_daily_report_date"
REPORT_TIMESTAMP_KEY = "last_daily_report_at"


def _utc_now(now: datetime | None = None) -> datetime:
    value = now or datetime.now(timezone.utc)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _load_dependencies():
    """Importa el bot solo cuando el reporte realmente está debido."""
    from telegram import Bot

    from src.bot import common
    from src.bot.briefings import _deliver_scheduled_brief, build_hoy_text

    return common, Bot, build_hoy_text, _deliver_scheduled_brief


async def run_daily_report(*, if_due: bool = False, force: bool = False, now: datetime | None = None) -> dict:
    """Envía el briefing una vez al día a las ``DAILY_BRIEF_HOUR`` UTC.

    ``if_due=True`` hace que las ejecuciones horarias fuera de la franja no
    generen llamadas al LLM. Si la entrega no llega a ningún destino, no se marca
    el día como enviado y el siguiente cron puede reintentarlo.
    """
    current = _utc_now(now)
    today = current.date().isoformat()
    check_due = if_due and not force
    if check_due and current.hour < DAILY_BRIEF_HOUR:
        return {"success": True, "skipped": True, "reason": "not_due", "date": today}
    if not TELEGRAM_TOKEN:
        raise RuntimeError("Falta TELEGRAM_TOKEN para entregar el reporte diario")

    common, bot_class, build_text, deliver_brief = _load_dependencies()
    if check_due:
        last_date = await asyncio.to_thread(common.db.get_state, REPORT_DATE_KEY)
        if last_date == today:
            return {"success": True, "skipped": True, "reason": "already_sent", "date": today}

    text = await build_text()
    async with bot_class(token=TELEGRAM_TOKEN) as bot:
        delivered = await deliver_brief(bot, text)

    if delivered <= 0:
        return {
            "success": False,
            "skipped": False,
            "delivered": 0,
            "date": today,
            "error": "El reporte diario no llegó a ningún destino",
        }

    await asyncio.to_thread(common.db.set_state, REPORT_DATE_KEY, today)
    await asyncio.to_thread(common.db.set_state, REPORT_TIMESTAMP_KEY, current.isoformat())
    logger.info("☀️ Reporte diario enviado a %d destino(s) para %s", delivered, today)
    return {"success": True, "skipped": False, "delivered": delivered, "date": today}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--if-due", action="store_true", help="Solo envía si ya llegó la hora diaria UTC")
    parser.add_argument("--force", action="store_true", help="Ignora la hora y el control de duplicados")
    args = parser.parse_args()
    try:
        result = asyncio.run(run_daily_report(if_due=args.if_due, force=args.force))
    except Exception as exc:  # noqa: BLE001
        detail = str(exc)[:300]
        if TELEGRAM_TOKEN:
            detail = detail.replace(TELEGRAM_TOKEN, "[REDACTED]")
        logger.error("No se pudo entregar el reporte diario: %s", detail)
        print(json.dumps({"success": False, "error": detail}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("success") else 1


if __name__ == "__main__":
    raise SystemExit(main())
