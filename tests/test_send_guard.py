"""Fusible de envíos, aviso de fuentes caídas y canary (sin red)."""

from datetime import datetime, timedelta, timezone

from src import send_guard
from src.canary import evaluate, render_report
from src.db import Database

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


def _db(tmp_path):
    return Database(str(tmp_path / "guard.db"))


class TestFusible:
    def test_bloquea_al_superar_el_limite(self, tmp_path, monkeypatch):
        monkeypatch.setattr("src.config.MAX_BROADCASTS_PER_DAY", 3)
        db = _db(tmp_path)
        assert [send_guard.try_acquire_send_slot(db, "alert", now=NOW) for _ in range(4)] == [
            True, True, True, False,
        ]
        assert send_guard.sends_in_window(db, now=NOW) == 3

    def test_ventana_movil_de_24h(self, tmp_path, monkeypatch):
        monkeypatch.setattr("src.config.MAX_BROADCASTS_PER_DAY", 1)
        db = _db(tmp_path)
        assert send_guard.try_acquire_send_slot(db, "alert", now=NOW)
        assert not send_guard.try_acquire_send_slot(db, "alert", now=NOW + timedelta(hours=23))
        assert send_guard.try_acquire_send_slot(db, "alert", now=NOW + timedelta(hours=24, minutes=1))

    def test_fail_open_si_la_bd_falla(self):
        class _BrokenDb:
            def get_state(self, key):
                raise RuntimeError("bd caída")

        assert send_guard.try_acquire_send_slot(_BrokenDb(), "alert") is True

    def test_aviso_al_admin_una_vez_por_ventana(self, tmp_path):
        db = _db(tmp_path)
        assert send_guard.claim_breaker_warning(db, now=NOW)
        assert not send_guard.claim_breaker_warning(db, now=NOW + timedelta(hours=5))
        assert send_guard.claim_breaker_warning(db, now=NOW + timedelta(hours=25))

    def test_entrega_fallida_libera_el_aviso(self, tmp_path):
        db = _db(tmp_path)
        assert send_guard.claim_breaker_warning(db, now=NOW)
        send_guard.release_breaker_warning(db)
        assert send_guard.claim_breaker_warning(db, now=NOW + timedelta(minutes=1))

    def test_liberar_hueco_si_no_se_entrego(self, tmp_path, monkeypatch):
        monkeypatch.setattr("src.config.MAX_BROADCASTS_PER_DAY", 1)
        db = _db(tmp_path)
        assert send_guard.try_acquire_send_slot(db, "alert", now=NOW)
        send_guard.release_send_slot(db, "alert", now=NOW)
        assert send_guard.try_acquire_send_slot(db, "alert", now=NOW)

    def test_reserva_concurrente_no_supera_el_limite(self, tmp_path, monkeypatch):
        import threading

        monkeypatch.setattr("src.config.MAX_BROADCASTS_PER_DAY", 3)
        db = _db(tmp_path)
        results: list[bool] = []
        lock = threading.Lock()

        def worker():
            ok = send_guard.try_acquire_send_slot(db, "alert")
            with lock:
                results.append(ok)

        threads = [threading.Thread(target=worker) for _ in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert results.count(True) == 3


class TestFusibleEnUpdater:
    async def test_alerta_bloqueada_por_fusible_no_se_envia(self, tmp_path, monkeypatch):
        from tests.test_digest import OLD, _make_updater, _models

        monkeypatch.setattr("src.config.ALERT_COOLDOWN_HOURS", 0)
        monkeypatch.setattr("src.config.MAX_BROADCASTS_PER_DAY", 1)
        monkeypatch.setattr("src.updater.ADMIN_CHAT_ID", "999")
        fetch_results = {"arena": {"status": "ok", "models": _models(swap_top=True)}}
        updater, bot, fetcher = _make_updater(tmp_path, monkeypatch, fetch_results, old_snapshot=OLD)

        await updater.check_and_update()
        alerts_before = [m for m in bot.sent if str(m["chat_id"]) == "777"]
        assert len(alerts_before) == 1

        models2 = _models()
        models2[0]["rank"], models2[2]["rank"] = 3, 1
        fetcher.results = {"arena": {"status": "ok", "models": models2}}
        res = await updater.check_and_update()
        assert res["broadcast_skipped"] == "daily_cap"
        assert len([m for m in bot.sent if str(m["chat_id"]) == "777"]) == 1, "sin segunda alerta"
        warnings = [m for m in bot.sent if str(m["chat_id"]) == "999" and "Fusible" in m["text"]]
        assert len(warnings) == 1, "el admin recibe un único aviso del fusible"

        # Tercer intento: ni alerta ni segundo aviso al admin.
        models3 = _models()
        models3[0]["rank"], models3[3]["rank"] = 4, 1
        fetcher.results = {"arena": {"status": "ok", "models": models3}}
        await updater.check_and_update()
        assert len([m for m in bot.sent if str(m["chat_id"]) == "999" and "Fusible" in m["text"]]) == 1
        assert len([m for m in bot.sent if str(m["chat_id"]) == "777"]) == 1


class TestFuentesCaidas:
    SNAP = {
        "generated_at": "x",
        "sources": {
            "arena": {"status": "ok"},
            "huggingface": {"status": "stale", "stale_since": (NOW - timedelta(days=8)).isoformat()},
            "openrouter": {"status": "stale", "stale_since": (NOW - timedelta(days=20)).isoformat(),
                           "last_successful_fetch_at": "None"},
            "github": {"status": "stale", "stale_since": (NOW - timedelta(hours=10)).isoformat()},
        },
    }

    def test_solo_fuentes_caidas_hace_dias(self):
        items = send_guard.stale_source_warnings(self.SNAP, min_days=3, now=NOW)
        assert items == [("openrouter", 20), ("huggingface", 8)], "GitHub (10 h) no se señala"

    def test_render_bloque(self, monkeypatch):
        monkeypatch.setattr(send_guard, "_now", lambda: NOW)
        text = send_guard.render_stale_warning(self.SNAP, min_days=3)
        assert "Hugging Face (8 días)" in text
        assert "OpenRouter" in text
        assert "GitHub" not in text

    def test_fuente_retirada_no_cuenta_como_caida(self):
        snap = {"sources": {"design": {"status": "stale", "stale_since": (NOW - timedelta(days=7)).isoformat()}}}
        assert send_guard.stale_source_warnings(snap, min_days=3, now=NOW) == []

    def test_todo_sano_no_muestra_nada(self):
        assert send_guard.render_stale_warning({"sources": {"arena": {"status": "ok"}}}) == ""
        assert send_guard.render_stale_warning(None) == ""


class TestCanary:
    def test_detecta_parser_roto(self):
        results = {
            "arena": {"status": "ok", "models": [{"rank": i + 1, "model": f"m{i}"} for i in range(12)]},
            "openrouter": {"status": "error", "error": "OpenRouter: solo 0 filas parseadas"},
            "github": {"status": "ok", "items": []},
            "hackernews": {"status": "ok", "items": [{"title": "t"}]},
        }
        rows, ok = evaluate(results)
        assert ok is False
        by_src = {r["source"]: r for r in rows}
        assert by_src["openrouter"]["ok"] is False
        assert by_src["github"]["ok"] is True, "semana sin repos de IA no es fallo"
        assert by_src["huggingface"]["ok"] is True, "Hugging Face es opcional"
        report = render_report(rows, ok)
        assert "❌" in report and "0 filas parseadas" in report

    def test_todo_ok(self):
        results = {
            "arena": {"status": "ok", "models": [{"rank": i + 1, "model": f"m{i}"} for i in range(12)]},
            "openrouter": {"status": "ok", "models": [{"rank": i + 1, "model": f"o{i}"} for i in range(6)]},
            "github": {"status": "ok", "items": [{"full_name": "a/b"}]},
            "hackernews": {"status": "ok", "items": [{"title": "t"}]},
            "huggingface": {"status": "ok", "items": [{"id": "x"}]},
        }
        rows, ok = evaluate(results)
        assert ok is True

    def test_huggingface_vacio_no_rompe_el_canary(self):
        results = {
            "arena": {"status": "ok", "models": [{"rank": i + 1, "model": f"m{i}"} for i in range(12)]},
            "openrouter": {"status": "ok", "models": [{"rank": i + 1, "model": f"o{i}"} for i in range(6)]},
            "github": {"status": "ok", "items": []},
            "hackernews": {"status": "ok", "items": [{"title": "t"}]},
            "huggingface": {"status": "ok", "items": []},
        }
        rows, ok = evaluate(results)
        assert ok is True
        assert "(opcional)" in {r["source"]: r for r in rows}["huggingface"]["detail"]

    def test_saltos_de_linea_no_rompen_la_tabla(self):
        rows = [{"source": "x", "ok": False, "count": 0, "method": "-", "detail": "línea 1\nlínea 2 | pipe"}]
        report = render_report(rows, False)
        row = next(line for line in report.splitlines() if line.startswith("| x |"))
        assert "línea 1 línea 2 \\| pipe" in row


class TestFusibleEnBriefing:
    async def test_briefing_bloqueado_avisa_admin_una_vez(self, tmp_path, monkeypatch):
        from src.bot import briefings as m
        from src.bot import common

        db = _db(tmp_path)
        db.add_subscriber("777")
        sent: list[tuple] = []

        async def fake_send_html(bot, chat_id, text, **kwargs):
            sent.append((str(chat_id), text))
            return True

        monkeypatch.setattr(common, "db", db)
        monkeypatch.setattr(common, "send_html", fake_send_html)
        monkeypatch.setattr(m, "PUBLIC_CHANNEL_ID", "")
        monkeypatch.setattr(m, "ADMIN_CHAT_ID", "999")
        monkeypatch.setattr("src.config.MAX_BROADCASTS_PER_DAY", 1)

        await m._deliver_scheduled_brief(None, "briefing 1")
        await m._deliver_scheduled_brief(None, "briefing 2")
        await m._deliver_scheduled_brief(None, "resumen", kind="weekly")

        assert [t for c, t in sent if c == "777"] == ["briefing 1"]
        warnings = [t for c, t in sent if c == "999" and "Fusible" in t]
        assert len(warnings) == 1

    async def test_aviso_fallido_al_admin_se_reintenta(self, tmp_path, monkeypatch):
        from src.bot import briefings as m
        from src.bot import common

        db = _db(tmp_path)
        db.add_subscriber("777")
        attempts: list[str] = []

        async def failing_admin_send(bot, chat_id, text, **kwargs):
            attempts.append(str(chat_id))
            return str(chat_id) != "999"  # Telegram falla para el admin

        monkeypatch.setattr(common, "db", db)
        monkeypatch.setattr(common, "send_html", failing_admin_send)
        monkeypatch.setattr(m, "PUBLIC_CHANNEL_ID", "")
        monkeypatch.setattr(m, "ADMIN_CHAT_ID", "999")
        monkeypatch.setattr("src.config.MAX_BROADCASTS_PER_DAY", 1)

        await m._deliver_scheduled_brief(None, "b1")
        await m._deliver_scheduled_brief(None, "b2")
        await m._deliver_scheduled_brief(None, "b3")
        assert attempts.count("999") == 2, "el aviso no entregado no se da por enviado"

    async def test_briefing_sin_destinatarios_no_consume_cupo(self, tmp_path, monkeypatch):
        from src.bot import briefings as m
        from src.bot import common

        db = _db(tmp_path)

        async def fake_send_html(bot, chat_id, text, **kwargs):
            return True

        monkeypatch.setattr(common, "db", db)
        monkeypatch.setattr(common, "send_html", fake_send_html)
        monkeypatch.setattr(m, "PUBLIC_CHANNEL_ID", "")
        monkeypatch.setattr(m, "ADMIN_CHAT_ID", "")
        assert await m._deliver_scheduled_brief(None, "nadie lo recibe") == 0
        assert send_guard.sends_in_window(db) == 0


class TestSuscriptorInalcanzable:
    async def test_briefing_da_de_baja_a_quien_bloqueo_el_bot(self, tmp_path, monkeypatch):
        """send_html se tragaba el Forbidden: los chats bloqueados nunca se daban de baja."""
        from src.bot import briefings as m
        from src.bot import common

        db = _db(tmp_path)
        db.add_subscriber("777")
        db.add_subscriber("888")

        class Bot:
            def __init__(self):
                self.sent = []

            async def send_message(self, chat_id, text, **kwargs):
                if str(chat_id) == "888":
                    raise Exception("Forbidden: bot was blocked by the user")
                self.sent.append(str(chat_id))

        bot = Bot()
        monkeypatch.setattr(common, "db", db)
        monkeypatch.setattr(m, "PUBLIC_CHANNEL_ID", "")
        monkeypatch.setattr(m, "ADMIN_CHAT_ID", "")

        assert await m._deliver_scheduled_brief(bot, "briefing") == 1
        assert bot.sent == ["777"], "al bloqueado no se le reintenta en texto plano"
        remaining = {str(s["chat_id"]) for s in db.list_subscribers_with_prefs()}
        assert remaining == {"777"}

    async def test_send_html_por_defecto_no_relanza(self):
        from src.bot import common

        class Bot:
            async def send_message(self, chat_id, text, **kwargs):
                raise Exception("Forbidden: bot was blocked by the user")

        assert await common.send_html(Bot(), 1, "hola") is False


    async def test_fallo_al_dar_de_baja_no_corta_el_reparto(self, tmp_path, monkeypatch):
        from src.bot import briefings as m
        from src.bot import common

        db = _db(tmp_path)
        for cid in ("111", "888", "999"):
            db.add_subscriber(cid)

        def broken_remove(cid):
            raise RuntimeError("database is locked")

        monkeypatch.setattr(db, "remove_subscriber", broken_remove)

        class Bot:
            def __init__(self):
                self.sent = []

            async def send_message(self, chat_id, text, **kwargs):
                if str(chat_id) == "888":
                    raise Exception("Forbidden: user is deactivated")
                self.sent.append(str(chat_id))

        bot = Bot()
        monkeypatch.setattr(common, "db", db)
        monkeypatch.setattr(m, "PUBLIC_CHANNEL_ID", "")
        monkeypatch.setattr(m, "ADMIN_CHAT_ID", "")
        assert await m._deliver_scheduled_brief(bot, "b") == 2
        assert sorted(bot.sent) == ["111", "999"]
