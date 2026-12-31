"""Orquestador de actualizaciones: fetch → validate → persist → detect → notify.

Reglas del safety net y del worker:
- Lock asíncrono global para impedir ejecuciones solapadas de Playwright (protege RAM).
- Cada fuente se valida ANTES de persistir; si falla, se conservan los datos previos como ``stale``.
- Deduplicación idempotente de cambios recientes (evita alertas duplicadas si conviven bot + backup).
- ``SKIP_TELEGRAM_BROADCAST`` permite que Actions guarde cambios sin broadcasts
  intermedios; el reporte diario se entrega desde el workflow.
- Digest diario (anti-spam): máximo 1 broadcast cada ``ALERT_COOLDOWN_HOURS`` (24 h por defecto).
  Los cambios del cooldown se guardan y aparecen en ``/hoy`` y en el briefing diario.
  Solo los repos virales (``VIRAL_MIN_STARS`` / ``VIRAL_ACCEL_STARS``) avisan al instante,
  sin repetir el bypass del mismo repo en 24 h (estado persistido tras entrega).
- Fusible global (``src/send_guard.py``): máximo ``MAX_BROADCASTS_PER_DAY`` envíos automáticos en 24 h.
- Los avisos de error al admin también se limitan (cada error, máximo 1 cada 6 h tras entrega confirmada).
"""

import asyncio
import json
import logging
import os
from datetime import datetime, timedelta, timezone

import httpx

import src.config as cfg
from src.artificial_analysis import SOURCE as AA_SOURCE
from src.artificial_analysis import fetch_artificial_analysis
from src.config import ADMIN_CHAT_ID, PUBLIC_CHANNEL_ID, TELEGRAM_TOKEN
from src.db import Database, utc_now_iso
from src.detector import (
    change_summary,
    compact_snapshot_for_state,
    detect_changes,
    filter_events_for_preference,
    is_viral_event,
    merge_notified_baseline,
    render_alert,
)
from src.fetcher import DataFetcher
from src.html_utils import escape_html, split_html_message, strip_html
from src.keepalive import RUNTIME_STATE
from src.send_guard import (
    breaker_warning_text,
    claim_breaker_warning,
    release_breaker_warning,
    release_send_slot,
    try_acquire_send_slot,
)
from src.telegram_errors import is_unreachable_chat_error
from src.trending import fetch_trending
from src.validator import is_legacy_snapshot, validate_source

logger = logging.getLogger(__name__)


class DataUpdater:
    """Maneja la actualización periódica de datos de rankings y tendencias."""

    def __init__(self, bot=None, brain=None):
        self.bot = bot
        self.fetcher = DataFetcher()
        self._brain = brain
        self.db = Database()
        self.output_path = os.path.join("data", "rankings.json")
        self.last_check: str | None = None
        self.last_change: str | None = None
        self._lock = asyncio.Lock()

    @property
    def brain(self):
        if self._brain is None:
            from src.brain import get_brain

            self._brain = get_brain()
        return self._brain

    # ------------------------------------------------------------------ datos

    def _load_snapshot(self) -> dict | None:
        """Último snapshot estructurado (SQLite primero, fichero como respaldo)."""
        snap = self.db.get_latest_snapshot()
        if isinstance(snap, dict) and isinstance(snap.get("data"), dict):
            return snap["data"]
        if os.path.exists(self.output_path):
            try:
                with open(self.output_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    return data
            except (OSError, json.JSONDecodeError) as exc:
                logger.warning("No se pudo leer el snapshot local: %s", exc)
        return None

    def _is_recent_duplicate_change(self, summary: str, hours: int = 2) -> bool:
        """Evita emitir dos veces exactamente el mismo cambio si comparten BD (ej. Turso)."""
        cutoff = (datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=hours)).isoformat()
        for ch in self.db.get_changes(days=1):
            if ch.get("detected_at", "") >= cutoff and ch.get("summary") == summary:
                return True
        return False

    def _get_notified_baseline(self, fallback_old: dict | None) -> dict | None:
        """Recupera el baseline del último aviso emitido (para detectar deriva gradual)."""
        getter = getattr(self.db, "get_state", None)
        if callable(getter):
            saved = getter("notified_snapshot")
            if isinstance(saved, dict) and isinstance(saved.get("sources"), dict):
                return saved
        if isinstance(fallback_old, dict) and not is_legacy_snapshot(fallback_old):
            compact = compact_snapshot_for_state(fallback_old)
            setter = getattr(self.db, "set_state", None)
            if callable(setter):
                setter("notified_snapshot", compact)
            return compact
        return None

    def _update_notified_baseline(
        self,
        baseline: dict | None,
        new_snapshot: dict,
        alerted_sources: set[str],
    ) -> None:
        setter = getattr(self.db, "set_state", None)
        if not callable(setter):
            return
        updated = merge_notified_baseline(baseline, new_snapshot, alerted_sources)
        setter("notified_snapshot", updated)

    def _in_alert_cooldown(self) -> bool:
        """True si ya se envió un broadcast dentro de ``ALERT_COOLDOWN_HOURS``.

        El cooldown convierte las alertas instantáneas en un digest diario:
        los cambios se siguen guardando (``/hoy`` y briefing diario) sin
        enviar mensajes intermedios. ``ALERT_COOLDOWN_HOURS=0`` lo desactiva.
        """
        try:
            cooldown_hours = float(getattr(cfg, "ALERT_COOLDOWN_HOURS", 24) or 0)
        except (TypeError, ValueError):
            cooldown_hours = 24.0
        if cooldown_hours <= 0:
            return False
        try:
            last = self.db.get_state("last_broadcast_at")
            if not last:
                return False
            last_dt = datetime.fromisoformat(str(last).replace("Z", "+00:00"))
            if last_dt.tzinfo is None:
                last_dt = last_dt.replace(tzinfo=timezone.utc)
            return (datetime.now(timezone.utc) - last_dt) < timedelta(hours=cooldown_hours)
        except Exception:  # noqa: BLE001
            return False

    def _recent_repo_alerts(self) -> dict[str, str]:
        """Repos ya notificados en 24 h; persistido para sobrevivir a reinicios.

        El delta de estrellas usa una ventana móvil y cambia en cada check:
        deduplicar solo por el texto del resumen no evita repetir el mismo repo.
        """
        recent = {}
        try:
            raw = self.db.get_state("repo_alerts_sent_at")
            now = datetime.now(timezone.utc)
            for name, value in (raw.items() if isinstance(raw, dict) else []):
                try:
                    ts = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
                    if ts.tzinfo is None:
                        ts = ts.replace(tzinfo=timezone.utc)
                    if now - ts < timedelta(hours=24):
                        recent[str(name).casefold()] = value
                except (TypeError, ValueError):
                    continue
        except Exception as exc:  # noqa: BLE001
            logger.warning("No se pudo leer el cooldown por repositorio: %s", exc)
        return recent

    def _pending_viral_events(self, events: list[dict]) -> list[dict]:
        recent = self._recent_repo_alerts()
        return [
            event for event in events
            if is_viral_event(event)
            and not any(str(name).casefold() in recent for name in event.get("models", []))
        ]

    def _mark_broadcast(self, events: list[dict] | None = None) -> None:
        """Registra solo entregas confirmadas: cooldown global y de cada repo."""
        try:
            now = utc_now_iso()
            self.db.set_state("last_broadcast_at", now)
            recent = self._recent_repo_alerts()
            for event in events or []:
                if event.get("source") == "github":
                    for name in event.get("models", []):
                        recent[str(name).casefold()] = now
            self.db.set_state("repo_alerts_sent_at", recent)
        except Exception as exc:  # noqa: BLE001
            logger.warning("No se pudo registrar el último broadcast: %s", exc)

    async def _set_runtime_state(self, key: str, value) -> None:
        """Mantiene telemetría local y la comparte con el webhook mediante Turso."""
        RUNTIME_STATE[key] = value
        try:
            await asyncio.to_thread(self.db.set_state, f"runtime:{key}", value)
        except Exception as exc:  # noqa: BLE001
            logger.warning("No se pudo persistir la telemetría %s: %s", key, exc)

    @staticmethod
    def _error_state_key(error_msg: str) -> str:
        import hashlib

        digest = hashlib.sha1(error_msg[:500].encode("utf-8", "ignore")).hexdigest()[:16]
        return f"error_notify:{digest}"

    def _should_notify_error(self, error_msg: str, hours: int = 6) -> bool:
        """Limita los avisos de error al admin: cada error distinto, máximo 1 cada ``hours``.

        El cooldown se guarda por error (hash del mensaje), así que alternar errores
        no reinicia el límite de ninguno. Solo consulta; ``_mark_error_notified``
        registra el aviso tras una entrega confirmada.
        """
        try:
            last_at = self.db.get_state(self._error_state_key(error_msg))
            if not last_at:
                return True
            last_dt = datetime.fromisoformat(str(last_at).replace("Z", "+00:00"))
            if last_dt.tzinfo is None:
                last_dt = last_dt.replace(tzinfo=timezone.utc)
            return (datetime.now(timezone.utc) - last_dt) >= timedelta(hours=hours)
        except Exception:  # noqa: BLE001
            return True

    def _mark_error_notified(self, error_msg: str) -> None:
        try:
            self.db.set_state(self._error_state_key(error_msg), utc_now_iso())
        except Exception as exc:  # noqa: BLE001
            logger.warning("No se pudo registrar el aviso de error: %s", exc)

    async def check_and_update(self, force: bool = False) -> dict:
        now_iso = utc_now_iso()
        result = {
            "success": False,
            "updated": False,
            "changes_detected": False,
            "message": "",
            "timestamp": now_iso,
        }

        if self._lock.locked():
            result["message"] = "Ya hay una actualización en curso; espera unos segundos."
            return result

        async with self._lock:
            try:
                logger.info("🔄 Iniciando verificación horaria de actualizaciones...")
                old = await asyncio.to_thread(self._load_snapshot)
                if isinstance(old, dict) and old.get("generated_at"):
                    result["last_update"] = old["generated_at"]

                baseline_snap = await asyncio.to_thread(self._get_notified_baseline, old)
                star_baselines = await asyncio.to_thread(self.db.get_repo_stars_baseline, 24)

                # 1. Captura: rankings + tendencias
                fetched = await self.fetcher.fetch_all()
                fetched.update(await fetch_trending())
                prev_sources = (old or {}).get("sources") if isinstance(old, dict) else None
                prev_aa = prev_sources.get(AA_SOURCE) if isinstance(prev_sources, dict) else None
                try:
                    aa_payload = await fetch_artificial_analysis(prev_aa)
                except Exception as exc:  # noqa: BLE001 — opcional: nunca tumba el resto de fuentes
                    logger.error("Artificial Analysis: %s", exc, exc_info=True)
                    aa_payload = {"status": "error", "error": f"Artificial Analysis: {exc}"[:300]}
                if aa_payload is not None:  # None = sin clave: la fuente no existe
                    fetched[AA_SOURCE] = aa_payload
                result["sources_scraped"] = list(fetched)

                # 2. Safety net: fuente inválida conserva sus datos anteriores
                merged: dict[str, dict] = {}
                stale: list[str] = []
                snap_iso = utc_now_iso()
                old_sources = (old or {}).get("sources") if isinstance(old, dict) else None
                old_sources = old_sources if isinstance(old_sources, dict) else {}

                for source, payload in fetched.items():
                    errors = validate_source(source, payload)
                    if not errors:
                        if (
                            source == "arena"
                            and payload.get("method") == "api"
                            and isinstance(old_sources.get("arena"), dict)
                        ):
                            new_models = list(payload.get("models") or [])
                            new_cats = {m.get("category") for m in new_models if isinstance(m, dict) and m.get("category")}
                            prev_models = old_sources["arena"].get("models") or []
                            extra_multimodal = [
                                m
                                for m in prev_models
                                if isinstance(m, dict) and m.get("category") and m.get("category") not in new_cats
                            ]
                            if extra_multimodal:
                                payload = {**payload, "models": new_models + extra_multimodal}
                        merged[source] = {
                            **payload,
                            "last_checked_at": snap_iso,
                            # Captura reutilizada (Artificial Analysis cada N h): conserva su fecha real.
                            "last_successful_fetch_at": (payload.get("fetched_at") if payload.get("cached") else None)
                            or snap_iso,
                        }
                        continue

                    stale.append(source)
                    previous = old_sources.get(source)
                    if isinstance(previous, dict) and previous.get("status") in ("ok", "stale"):
                        merged[source] = {
                            **previous,
                            "status": "stale",
                            "error": "; ".join(errors)[:300],
                            "last_checked_at": snap_iso,
                            "last_successful_fetch_at": previous.get("last_successful_fetch_at")
                            or previous.get("fetched_at"),
                            "stale_since": previous.get("stale_since") or snap_iso,
                        }
                        if source == "openrouter" and isinstance(payload, dict):
                            # El ranking de uso puede fallar, pero el catálogo público
                            # (/api/v1/models) es independiente: refrescamos modelos
                            # gratis y recientes para no congelarlos con el ranking.
                            # La clave solo existe si el catálogo respondió; una lista vacía
                            # también es válida y debe reemplazar modelos que ya no son gratis.
                            fresh_free = payload.get("free_models")
                            if isinstance(fresh_free, list):
                                merged[source]["free_models"] = fresh_free
                                merged[source]["recent_models"] = payload.get("recent_models") or []
                                merged[source]["catalog_refreshed_at"] = snap_iso
                        logger.warning("🛡️ Safety net: %s inválida; se conservan datos previos. %s", source, errors[:3])
                    else:
                        merged[source] = (
                            {**payload, "last_checked_at": snap_iso}
                            if isinstance(payload, dict)
                            else {"status": "error", "error": str(payload)[:300], "last_checked_at": snap_iso}
                        )
                        logger.error("Fuente %s falló y no hay datos previos: %s", source, errors[:3])

                snapshot = {"generated_at": snap_iso, "sources": merged}

                # 3. Persistencia atómica: SQLite/Turso + fichero JSON
                await asyncio.to_thread(self.db.save_snapshot, snapshot)
                out_dir = os.path.dirname(self.output_path)
                if out_dir:
                    os.makedirs(out_dir, exist_ok=True)
                tmp_path = f"{self.output_path}.tmp"
                with open(tmp_path, "w", encoding="utf-8") as f:
                    json.dump(snapshot, f, ensure_ascii=False, indent=2)
                os.replace(tmp_path, self.output_path)

                result["success"] = True
                result["updated"] = True
                self.last_check = snap_iso

                gh = merged.get("github") or {}
                if gh.get("status") == "ok" and gh.get("items"):
                    try:
                        await asyncio.to_thread(self.db.save_repo_stars, gh["items"])
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("No se pudo guardar historial de estrellas: %s", exc)

                # 4. Detección de cambios (diff determinista con acumulación sobre baseline)
                events = detect_changes(
                    old,
                    snapshot,
                    star_baselines=star_baselines,
                    baseline_snapshot=baseline_snap,
                )
                baseline = is_legacy_snapshot(old)
                skip_broadcast = bool(cfg.SKIP_TELEGRAM_BROADCAST)

                if baseline_snap is None and not is_legacy_snapshot(snapshot):
                    await asyncio.to_thread(self._update_notified_baseline, None, snapshot, set(merged))

                if events:
                    summary = change_summary(events)
                    already_sent = await asyncio.to_thread(self._is_recent_duplicate_change, summary)
                    if not already_sent:
                        await asyncio.to_thread(self.db.save_change, summary)
                    self.last_change = snap_iso
                    RUNTIME_STATE["last_change"] = snap_iso
                    result["events_count"] = len(events)
                    result["events_preview"] = render_alert(events)

                    if force:
                        result["message"] = f"Actualización forzada completada ({len(events)} cambio(s) registrados)"
                    elif skip_broadcast or already_sent:
                        if already_sent:
                            alerted_sources = {e.get("source") for e in events if e.get("source")}
                            await asyncio.to_thread(
                                self._update_notified_baseline, baseline_snap, snapshot, alerted_sources
                            )
                        reason = "modo respaldo silencioso" if skip_broadcast else "cambio ya notificado recientemente"
                        result["message"] = f"Cambios detectados ({len(events)}), broadcast omitido ({reason})"
                        logger.info("ℹ️ %s", result["message"])
                    else:
                        in_cooldown = await asyncio.to_thread(self._in_alert_cooldown)
                        viral_events = await asyncio.to_thread(self._pending_viral_events, events)
                        if in_cooldown and not viral_events:
                            # Digest diario: el cambio queda guardado para /hoy y el
                            # briefing, pero no se envía un mensaje intermedio.
                            alerted_sources = {e.get("source") for e in events if e.get("source")}
                            await asyncio.to_thread(
                                self._update_notified_baseline, baseline_snap, snapshot, alerted_sources
                            )
                            result["broadcast_skipped"] = "cooldown"
                            result["message"] = (
                                f"Cambios detectados ({len(events)}), broadcast omitido "
                                "(digest diario; se incluirán en /hoy)"
                            )
                            logger.info("ℹ️ %s", result["message"])
                        elif not await asyncio.to_thread(try_acquire_send_slot, self.db, "alert"):
                            # Fusible global agotado: se guarda el cambio, no se envía nada
                            # y se avisa al admin una sola vez por ventana de 24 h.
                            alerted_sources = {e.get("source") for e in events if e.get("source")}
                            await asyncio.to_thread(
                                self._update_notified_baseline, baseline_snap, snapshot, alerted_sources
                            )
                            await self._warn_breaker("alerta")
                            result["broadcast_skipped"] = "daily_cap"
                            result["message"] = (
                                f"Cambios detectados ({len(events)}), broadcast omitido "
                                "(fusible diario de envíos alcanzado)"
                            )
                            logger.warning("🧯 %s", result["message"])
                        else:
                            # Broadcast normal o viral: si hay cooldown solo se envían
                            # los repos virales; el resto va al digest diario.
                            send_events = viral_events if (in_cooldown and viral_events) else events
                            send_summary = change_summary(send_events) if send_events is not events else summary
                            result["changes_detected"] = True
                            result["comparison_result"] = send_summary
                            if ADMIN_CHAT_ID:
                                await asyncio.to_thread(self.db.ensure_subscriber, ADMIN_CHAT_ID)
                            alert = await self._compose_alert(send_events, send_summary)
                            delivered = await self._broadcast(alert, events=send_events)
                            RUNTIME_STATE["last_broadcast_count"] = delivered
                            if delivered > 0:
                                await asyncio.to_thread(self._mark_broadcast, send_events)
                            else:
                                # Sin destinatarios o todo falló: no consumir cupo del fusible.
                                await asyncio.to_thread(release_send_slot, self.db, "alert")
                            alerted_sources = {e.get("source") for e in events if e.get("source")}
                            await asyncio.to_thread(
                                self._update_notified_baseline, baseline_snap, snapshot, alerted_sources
                            )
                            if in_cooldown and viral_events:
                                result["message"] = (
                                    f"Repo viral detectado ({len(viral_events)} evento(s)), "
                                    f"enviado a {delivered} destino(s)"
                                )
                            else:
                                result["message"] = (
                                    f"Cambios detectados ({len(events)} eventos), enviado a {delivered} destino(s)"
                                )
                            logger.info("📣 %s", result["message"])
                elif force:
                    result["message"] = "Actualización forzada completada"
                elif stale:
                    result["message"] = f"Datos actualizados con {len(stale)} fuente(s) en stale: {', '.join(stale)}"
                elif baseline:
                    result["message"] = "Línea base estructurada establecida (primer snapshot)"
                else:
                    result["message"] = "Sin cambios detectados"
                    logger.info("✅ Sin cambios significativos.")

                await self._set_runtime_state("last_update_check", snap_iso)
                await self._set_runtime_state("last_update_message", result["message"])

                await asyncio.to_thread(self.db.cleanup_old_data)
                return result

            except Exception as e:
                error_msg = f"Error en actualización: {str(e)}"
                logger.error(error_msg, exc_info=True)
                result["message"] = error_msg
                result["error"] = str(e)
                await self._set_runtime_state("last_update_check", utc_now_iso())
                await self._set_runtime_state("last_update_message", error_msg[:200])
                if not cfg.SKIP_TELEGRAM_BROADCAST:
                    should_notify = await asyncio.to_thread(self._should_notify_error, error_msg)
                    if should_notify:
                        sent = await self._notify_admin(
                            f"⚠️ <b>Error en actualización automática</b>\n\n<code>{escape_html(error_msg[:500])}</code>",
                            is_error=True,
                        )
                        if sent:
                            await asyncio.to_thread(self._mark_error_notified, error_msg)
                    else:
                        logger.info("ℹ️ Error ya notificado recientemente; se omite aviso duplicado al admin.")
                return result

    # ------------------------------------------------------------- notificaciones

    async def _compose_alert(self, events: list[dict], summary: str) -> str:
        """Plantilla determinista; el LLM solo pule el boletín si está disponible."""
        template = render_alert(events)
        try:
            draft = await asyncio.to_thread(self.brain.draft_newsletter, template, summary)
            if draft and len(draft.strip()) > 50:
                return draft
        except Exception as exc:  # noqa: BLE001
            logger.warning("No se pudo pulir el boletín con LLM: %s", exc)
        return template

    async def _broadcast(self, text: str, events: list[dict] | None = None) -> int:
        """Envía alertas al canal público (si existe) y a los suscriptores según sus preferencias."""
        if not TELEGRAM_TOKEN or not text:
            logger.warning("Broadcast omitido: falta TELEGRAM_TOKEN o mensaje")
            return 0

        delivered = 0
        channel_ok = False

        if PUBLIC_CHANNEL_ID:
            try:
                await self._send_to(PUBLIC_CHANNEL_ID, text)
                delivered += 1
                channel_ok = True
            except Exception as exc:  # noqa: BLE001
                logger.error("No se pudo publicar en el canal público %s: %s", PUBLIC_CHANNEL_ID, exc)

        subs = [
            s
            for s in await asyncio.to_thread(self.db.list_subscribers_with_prefs)
            if s["chat_id"] and s["chat_id"] != "None"
        ]
        if not subs and (not PUBLIC_CHANNEL_ID or not channel_ok) and ADMIN_CHAT_ID:
            subs = [{"chat_id": str(ADMIN_CHAT_ID), "preferences": {"alerts": "all"}}]

        if not subs and not channel_ok:
            logger.warning("Broadcast omitido: sin suscriptores ni canal público operativo")
            return 0

        for idx, sub in enumerate(subs):
            chat_id = sub["chat_id"]
            prefs = sub.get("preferences") or {}
            pref = prefs.get("alerts", "all")
            watch_models = prefs.get("watch_models") or []
            if pref == "none":
                continue

            msg_to_send = text
            if events is not None and pref != "all":
                subset = filter_events_for_preference(events, pref, watch_models=watch_models)
                if not subset:
                    continue
                if len(subset) < len(events):
                    msg_to_send = render_alert(subset)

            try:
                await self._send_to(chat_id, msg_to_send)
                delivered += 1
            except Exception as exc:  # noqa: BLE001
                if is_unreachable_chat_error(exc):
                    logger.info("Suscriptor %s bloqueó o cerró el chat; desactivando suscripción.", chat_id)
                    await asyncio.to_thread(self.db.remove_subscriber, chat_id)
                else:
                    logger.error("No se pudo enviar a %s: %s", chat_id, exc)

            if idx + 1 < len(subs):
                await asyncio.sleep(0.05)

        return delivered

    async def _send_to(self, chat_id: str, text: str) -> None:
        target: int | str = int(chat_id) if str(chat_id).lstrip("-").isdigit() else str(chat_id)
        chunks = split_html_message(text, limit=4000)
        for chunk in chunks:
            if self.bot:
                try:
                    await self.bot.send_message(chat_id=target, text=chunk, parse_mode="HTML")
                except Exception as exc:  # noqa: BLE001
                    if is_unreachable_chat_error(exc):
                        raise
                    logger.warning("Fallo envío HTML a %s (%s); reintentando plano.", chat_id, exc)
                    await self.bot.send_message(chat_id=target, text=strip_html(chunk))
            else:
                url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
                async with httpx.AsyncClient(timeout=12.0) as client:
                    resp = await client.post(
                        url,
                        json={"chat_id": target, "text": chunk, "parse_mode": "HTML"},
                    )
                    if resp.status_code == 400:
                        logger.warning("Telegram rechazó HTML para %s; reintentando plano.", chat_id)
                        resp = await client.post(
                            url,
                            json={"chat_id": target, "text": strip_html(chunk)},
                        )
                    resp.raise_for_status()

    async def _warn_breaker(self, kind: str) -> None:
        """Avisa al admin (una vez cada 24 h) de que el fusible de envíos bloqueó un mensaje."""
        if not await asyncio.to_thread(claim_breaker_warning, self.db):
            return
        if not await self._notify_admin(breaker_warning_text(kind)):
            await asyncio.to_thread(release_breaker_warning, self.db)

    async def _notify_admin(self, text: str, is_error: bool = False) -> bool:
        """Envía un aviso al admin. Devuelve True solo si la entrega se confirmó."""
        if not ADMIN_CHAT_ID:
            return False
        try:
            await self._send_to(str(ADMIN_CHAT_ID), text)
            return True
        except Exception as exc:  # noqa: BLE001
            logger.error("No se pudo notificar al admin: %s", exc)
            return False

    # ------------------------------------------------------------------ estado

    def get_status(self) -> dict:
        return {
            "last_check": self.last_check,
            "last_change": self.last_change,
            "data_exists": os.path.exists(self.output_path),
            "output_path": self.output_path,
            "subscribers": len(self.db.list_subscribers()),
        }


async def update_data(bot=None, force: bool = False) -> dict:
    """Función standalone (GitHub Actions / manual): python -m src.update_data."""
    updater = DataUpdater(bot=bot)
    return await updater.check_and_update(force=force)
