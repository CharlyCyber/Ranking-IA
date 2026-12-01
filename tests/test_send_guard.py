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
        assert send_guard.should_warn_breaker(db, now=NOW)
        # Sin marcar (entrega no confirmada) se vuelve a intentar.
        assert send_guard.should_warn_breaker(db, now=NOW)
        send_guard.mark_breaker_warned(db, now=NOW)
        assert not send_guard.should_warn_breaker(db, now=NOW + timedelta(hours=5))
        assert send_guard.should_warn_breaker(db, now=NOW + timedelta(hours=25))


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
            "design": {"status": "stale", "stale_since": (NOW - timedelta(days=8)).isoformat()},
            "openrouter": {"status": "stale", "stale_since": (NOW - timedelta(days=20)).isoformat(),
                           "last_successful_fetch_at": "None"},
            "github": {"status": "stale", "stale_since": (NOW - timedelta(hours=10)).isoformat()},
        },
    }

    def test_solo_fuentes_caidas_hace_dias(self):
        items = send_guard.stale_source_warnings(self.SNAP, min_days=3, now=NOW)
        assert items == [("openrouter", 20), ("design", 8)], "GitHub (10 h) no se señala"

    def test_render_bloque(self, monkeypatch):
        monkeypatch.setattr(send_guard, "_now", lambda: NOW)
        text = send_guard.render_stale_warning(self.SNAP, min_days=3)
        assert "Design Arena (8 días)" in text
        assert "OpenRouter" in text
        assert "GitHub" not in text

    def test_todo_sano_no_muestra_nada(self):
        assert send_guard.render_stale_warning({"sources": {"arena": {"status": "ok"}}}) == ""
        assert send_guard.render_stale_warning(None) == ""


class TestCanary:
    def test_detecta_parser_roto(self):
        results = {
            "arena": {"status": "ok", "models": [{"rank": i + 1, "model": f"m{i}"} for i in range(12)]},
            "openrouter": {"status": "error", "error": "OpenRouter: solo 0 filas parseadas"},
            "design": {"status": "ok", "models": [{"rank": i + 1, "model": f"d{i}"} for i in range(6)]},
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
            "design": {"status": "ok", "models": [{"rank": i + 1, "model": f"d{i}"} for i in range(6)]},
            "github": {"status": "ok", "items": [{"full_name": "a/b"}]},
            "hackernews": {"status": "ok", "items": [{"title": "t"}]},
            "huggingface": {"status": "ok", "items": [{"id": "x"}]},
        }
        rows, ok = evaluate(results)
        assert ok is True


class TestFusibleEnBriefing:
    async def test_briefing_bloqueado_avisa_admin_una_vez(self, tmp_path, monkeypatch):
        import src.main as m

        db = _db(tmp_path)
        db.add_subscriber("777")
        sent: list[tuple] = []

        async def fake_send_html(bot, chat_id, text):
            sent.append((str(chat_id), text))

        monkeypatch.setattr(m, "db", db)
        monkeypatch.setattr(m, "send_html", fake_send_html)
        monkeypatch.setattr(m, "PUBLIC_CHANNEL_ID", "")
        monkeypatch.setattr(m, "ADMIN_CHAT_ID", "999")
        monkeypatch.setattr("src.config.MAX_BROADCASTS_PER_DAY", 1)

        await m._deliver_scheduled_brief(None, "briefing 1")
        await m._deliver_scheduled_brief(None, "briefing 2")
        await m._deliver_scheduled_brief(None, "resumen", kind="weekly")

        assert [t for c, t in sent if c == "777"] == ["briefing 1"]
        warnings = [t for c, t in sent if c == "999" and "Fusible" in t]
        assert len(warnings) == 1
