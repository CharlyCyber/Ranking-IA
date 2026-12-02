"""Briefing diario (/hoy, con caché), resumen semanal (/semanal) y su envío programado.
"""

import asyncio
import hashlib
import logging

from telegram import (
    Update,
)
from telegram.ext import (
    ContextTypes,
)

from src.bot import common
from src.bot.common import _strip_html
from src.bot.keyboards import build_main_keyboard
from src.brain import (
    snapshot_age_hours,
    snapshot_briefing_parts,
)
from src.config import (
    ADMIN_CHAT_ID,
    PUBLIC_CHANNEL_ID,
)
from src.html_utils import (
    escape_html,
)
from src.insights import AA_CREDIT, aa_models, fmt_aa_metrics
from src.send_guard import (
    breaker_warning_text,
    claim_breaker_warning,
    release_breaker_warning,
    release_send_slot,
    render_stale_warning,
    try_acquire_send_slot,
)
from src.trending import render_trending_brief

logger = logging.getLogger(__name__)


def _rankings_digest(snapshot: dict | None, changes: list[dict] | None = None) -> str:
    """Resumen completo y claro de rankings para el briefing: cambios + General + Código/Web."""
    parts: list[str] = []

    if changes is None:
        changes = common.db.get_changes(days=1)
    if changes:
        parts.append("🚨 <b>Cambios detectados (últimas 24 h)</b>")
        for c in changes[:3]:
            parts.append(f"• {escape_html(c['summary'][:400])}")

    if isinstance(snapshot, dict):
        arena = (snapshot.get("sources") or {}).get("arena") or {}
        arena_models = arena.get("models") or []
        top_text = sorted(
            [m for m in arena_models if m.get("category") in ("Text", None) and m.get("rank", 99) <= 6],
            key=lambda m: m.get("rank", 99),
        )
        if top_text:
            parts.append("🏆 <b>Top IA General (LMSYS Arena · ELO)</b>")
            for m in top_text:
                parts.append(f"  {m['rank']}. <b>{escape_html(m['model'])}</b> — <code>{m.get('score')}</code> elo")

        top_aa = aa_models(snapshot, limit=3)
        if top_aa:
            parts.append("\n🧠 <b>Top Inteligencia (Artificial Analysis)</b>")
            for m in top_aa:
                parts.append(f"  {m['rank']}. <b>{escape_html(m['model'])}</b> — {fmt_aa_metrics(m)}")

        top_code = sorted(
            [m for m in arena_models if m.get("category") == "Code" and m.get("rank", 99) <= 4],
            key=lambda m: m.get("rank", 99),
        )
        if top_code:
            parts.append("\n💻 <b>Top Programación (Arena · Code)</b>")
            for m in top_code:
                parts.append(f"  {m['rank']}. <b>{escape_html(m['model'])}</b> — <code>{m.get('score')}</code> elo")

        top_web = sorted(
            [m for m in arena_models if m.get("category") == "WebDev" and m.get("rank", 99) <= 3],
            key=lambda m: m.get("rank", 99),
        )
        if top_web:
            parts.append("\n🌐 <b>Top Desarrollo Web (Arena · WebDev)</b>")
            for m in top_web:
                parts.append(f"  {m['rank']}. <b>{escape_html(m['model'])}</b> — <code>{m.get('score')}</code> elo")

    if not parts:
        return "<i>Aún no hay cambios registrados hoy.</i>"
    return "\n".join(parts)


async def build_hoy_text() -> str:
    """Compone el briefing /hoy y lo cachea por snapshot para no gastar cuota repetida."""
    snapshot = await common.load_snapshot()
    # El aviso de fuentes caídas depende del día (no solo del snapshot): forma parte
    # de la clave de caché para no servir un /hoy cacheado sin el aviso.
    stale_note = render_stale_warning(snapshot)
    stale_block = f"\n\n{stale_note}" if stale_note else ""
    # La atribución a Artificial Analysis es obligatoria: se añade fuera del texto del LLM.
    if aa_models(snapshot, limit=1):
        stale_block += f"\n\n{AA_CREDIT}"
    stale_tag = hashlib.sha1(stale_note.encode("utf-8")).hexdigest()[:8] if stale_note else "ok"
    cache_key = (
        f"hoy:v4.6:{snapshot.get('generated_at')}:{stale_tag}"
        if isinstance(snapshot, dict) and snapshot.get("generated_at")
        else ""
    )
    if cache_key:
        cached = await asyncio.to_thread(common.db.get_briefing_cache, cache_key)
        if cached:
            return cached

    changes_24h = await asyncio.to_thread(common.db.get_changes, 1)
    rankings = _rankings_digest(snapshot, changes=changes_24h)
    sources = (snapshot or {}).get("sources") or {}
    trending = render_trending_brief(
        sources.get("github") or {},
        sources.get("hackernews") or {},
        sources.get("huggingface"),
    )

    try:
        _, trending_plain = snapshot_briefing_parts(snapshot)
        draft = await asyncio.to_thread(common.brain.draft_briefing, _strip_html(rankings), trending_plain)
        if draft:
            draft = f"{draft}{stale_block}"
            if cache_key:
                await asyncio.to_thread(common.db.save_briefing_cache, cache_key, draft)
            return draft
    except Exception as exc:  # noqa: BLE001
        logger.warning("Briefing sin pulir (%s)", exc)

    age = snapshot_age_hours(snapshot)
    freshness = f" (datos hace {age:.1f} h)" if age is not None else ""
    fallback = f"☀️ <b>Briefing de hoy</b>{freshness}\n\n{rankings}\n\n{trending}{stale_block}"
    if cache_key:
        await asyncio.to_thread(common.db.save_briefing_cache, cache_key, fallback)
    return fallback


async def build_weekly_digest_text() -> str:
    """Resumen semanal determinista (0 tokens): podio actual + cambios de los últimos 7 días."""
    snapshot, changes = await asyncio.gather(
        common.load_snapshot(),
        asyncio.to_thread(common.db.get_changes, 7),
    )
    lines = ["🗓 <b>Resumen Semanal del Ranking IA</b>"]
    if isinstance(snapshot, dict) and snapshot.get("generated_at"):
        lines.append(f"🕒 <i>Corte: {escape_html(str(snapshot['generated_at'])[:16].replace('T', ' '))} UTC</i>")

    if changes:
        lines.append(f"\n📌 <b>Movimientos destacados de la semana ({len(changes)}):</b>")
        for ch in changes[:6]:
            ts = str(ch.get("detected_at", ""))[:10]
            lines.append(f"• <code>{escape_html(ts)}</code> — {escape_html(str(ch.get('summary', ''))[:220])}")
    else:
        lines.append("\n🧘 <i>Semana tranquila: sin cambios importantes que superaran el umbral de alerta.</i>")

    sources = (snapshot or {}).get("sources") or {}
    arena_models = (sources.get("arena") or {}).get("models") or []
    top_text = sorted(
        [m for m in arena_models if m.get("category") in ("Text", None)],
        key=lambda m: m.get("rank", 999),
    )[:5]
    if top_text:
        lines.append("\n🏆 <b>Top 5 General (LMSYS Arena):</b>")
        for m in top_text:
            lines.append(f"  {m['rank']}. <b>{escape_html(m['model'])}</b> — <code>{m.get('score')}</code> elo")

    top_code = sorted(
        [m for m in arena_models if m.get("category") == "Code"],
        key=lambda m: m.get("rank", 999),
    )[:3]
    if top_code:
        lines.append("\n💻 <b>Top 3 Coding (Arena):</b>")
        for m in top_code:
            lines.append(f"  {m['rank']}. <b>{escape_html(m['model'])}</b> — <code>{m.get('score')}</code> elo")

    top_aa = aa_models(snapshot, limit=3)
    if top_aa:
        lines.append("\n🧠 <b>Top 3 Inteligencia (Artificial Analysis):</b>")
        for m in top_aa:
            lines.append(f"  {m['rank']}. <b>{escape_html(m['model'])}</b> — {fmt_aa_metrics(m)}")

    or_models = sorted((sources.get("openrouter") or {}).get("models") or [], key=lambda m: m.get("rank", 999))[:3]
    if or_models:
        lines.append("\n⚡ <b>Top 3 Uso OpenRouter:</b>")
        for m in or_models:
            lines.append(f"  {m['rank']}. <b>{escape_html(m['model'])}</b>")

    stale_note = render_stale_warning(snapshot)
    if stale_note:
        lines.append(f"\n{stale_note}")
    if top_aa:
        lines.append(f"\n{AA_CREDIT}")
    lines.append("\n💡 <i>Usa /seguir &lt;modelo&gt; para recibir alertas personalizadas o /menu para explorar todo.</i>")
    return "\n".join(lines)


async def semanal_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Comando: resumen semanal inmediato (0 cuota)."""
    text = await build_weekly_digest_text()
    await common.send_html(context.bot, update.effective_chat.id, text, reply_markup=build_main_keyboard())


async def hoy(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Comando: briefing inmediato cacheado de rankings + tendencias."""
    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action="typing")
    try:
        text = await build_hoy_text()
    except Exception as exc:  # noqa: BLE001
        logger.error("Error construyendo /hoy: %s", exc, exc_info=True)
        text = "⚠️ No pude construir el briefing ahora mismo. Inténtalo en unos minutos."
    await common.send_html(context.bot, update.effective_chat.id, text, reply_markup=build_main_keyboard())


async def _deliver_scheduled_brief(bot, text: str, kind: str = "briefing") -> int:
    """Envía un briefing programado respetando el fusible global. Devuelve destinos entregados."""
    if not await asyncio.to_thread(try_acquire_send_slot, common.db, kind):
        logger.warning("🧯 Fusible de envíos alcanzado: se omite el %s programado.", kind)
        if ADMIN_CHAT_ID and await asyncio.to_thread(claim_breaker_warning, common.db):
            delivered_warning = False
            try:
                delivered_warning = await common.send_html(bot, ADMIN_CHAT_ID, breaker_warning_text(kind))
            except Exception as exc:  # noqa: BLE001
                logger.error("No se pudo avisar al admin del fusible: %s", exc)
            if not delivered_warning:
                await asyncio.to_thread(release_breaker_warning, common.db)
        return 0

    delivered = 0
    channel_ok = False
    if PUBLIC_CHANNEL_ID:
        try:
            channel_ok = await common.send_html(bot, PUBLIC_CHANNEL_ID, text)
            delivered += int(channel_ok)
        except Exception as exc:  # noqa: BLE001
            logger.error("No se pudo enviar briefing al canal público %s: %s", PUBLIC_CHANNEL_ID, exc)

    subs = await asyncio.to_thread(common.db.list_subscribers_with_prefs)
    if not subs and (not PUBLIC_CHANNEL_ID or not channel_ok) and ADMIN_CHAT_ID:
        subs = [{"chat_id": str(ADMIN_CHAT_ID), "preferences": {"daily_brief": True}}]

    for idx, sub in enumerate(subs):
        if not (sub.get("preferences") or {}).get("daily_brief", True):
            continue
        cid = sub["chat_id"]
        try:
            target: int | str = int(cid) if str(cid).lstrip("-").isdigit() else str(cid)
            if await common.send_html(bot, target, text, raise_unreachable=True):
                delivered += 1
        except Exception as exc:  # noqa: BLE001
            if common.is_unreachable_chat_error(exc):
                logger.info("Suscriptor %s inalcanzable (%s); se da de baja.", cid, exc)
                try:
                    await asyncio.to_thread(common.db.remove_subscriber, cid)
                except Exception as db_exc:  # noqa: BLE001 — no cortar el reparto al resto
                    logger.error("No se pudo dar de baja a %s: %s", cid, db_exc)
            else:
                logger.error("No se pudo enviar el briefing a %s: %s", cid, exc)
        if idx + 1 < len(subs):
            await asyncio.sleep(0.05)

    if delivered == 0:
        # Nada llegó a nadie: no consumir cupo del fusible por un intento vacío.
        await asyncio.to_thread(release_send_slot, common.db, kind)
    return delivered


async def daily_briefing(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Job diario: envía el briefing al canal público y a suscriptores que lo tengan activo."""
    logger.info("☀️ [Job] Enviando briefing diario...")
    try:
        text = await build_hoy_text()
    except Exception as exc:  # noqa: BLE001
        logger.error("Briefing diario falló: %s", exc, exc_info=True)
        return
    await _deliver_scheduled_brief(context.bot, text)


async def weekly_digest(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Job dominical: envía el resumen semanal aunque haya sido una semana sin alertas."""
    logger.info("🗓 [Job] Enviando resumen semanal...")
    try:
        text = await build_weekly_digest_text()
    except Exception as exc:  # noqa: BLE001
        logger.error("Resumen semanal falló: %s", exc, exc_info=True)
        return
    await _deliver_scheduled_brief(context.bot, text, kind="weekly")
