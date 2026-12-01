"""Digest diario anti-spam: cooldown de alertas y bypass viral (sin LLM)."""

import json

from src.db import Database, utc_now_iso
from src.detector import has_viral_event, is_viral_event
from src.updater import DataUpdater


class FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, parse_mode=None):
        self.sent.append({"chat_id": chat_id, "text": text, "parse_mode": parse_mode})


class FakeBrain:
    def draft_newsletter(self, template, summary):
        return None

    def generate_response(self, query, context):
        return "respuesta fake"


class MutableFetcher:
    def __init__(self, results):
        self.results = results

    async def fetch_all(self):
        return {k: (dict(v) if isinstance(v, dict) else v) for k, v in self.results.items()}


def _models(n=10, swap_top=False):
    models = [{"rank": i + 1, "model": f"model-{i}", "score": 1400 - i, "votes": 1000} for i in range(n)]
    if swap_top:
        models[0]["rank"], models[1]["rank"] = 2, 1
    return models


def _trending(items=None):
    return {
        "github": {"status": "ok", "ai": [], "general": [], "items": items or [{"full_name": "a/b", "stars": 100}]},
        "hackernews": {"status": "ok", "items": [{"title": "t", "points": 100, "comments": 1, "url": "https://x"}]},
    }


OLD = {
    "generated_at": "2026-10-21T08:00:00",
    "sources": {
        "arena": {"status": "ok", "models": _models()},
        "github": {"status": "ok", "items": [{"full_name": "a/b", "stars": 100}]},
    },
}


def _make_updater(tmp_path, monkeypatch, fetch_results, trending_items=None, old_snapshot=None):
    monkeypatch.setattr("src.updater.Database", lambda: Database(str(tmp_path / "test.db")))
    fetcher = MutableFetcher(fetch_results)
    monkeypatch.setattr("src.updater.DataFetcher", lambda: fetcher)
    monkeypatch.setattr("src.updater.TELEGRAM_TOKEN", "test-token")

    async def fake_trending():
        return _trending(trending_items)

    monkeypatch.setattr("src.updater.fetch_trending", fake_trending)

    bot = FakeBot()
    updater = DataUpdater(bot=bot, brain=FakeBrain())
    updater.output_path = str(tmp_path / "rankings.json")
    updater.db.add_subscriber("777")
    if old_snapshot is not None:
        with open(updater.output_path, "w", encoding="utf-8") as f:
            json.dump(old_snapshot, f, ensure_ascii=False)
    return updater, bot, fetcher


class TestViralDetector:
    def test_repo_nuevo_muy_grande_es_viral(self):
        ev = {"source": "github", "kind": "new", "stars": 15000, "delta": 15000, "text": "x"}
        assert is_viral_event(ev) is True
        assert has_viral_event([ev]) is True

    def test_repo_con_aceleracion_extrema_es_viral(self):
        ev = {"source": "github", "kind": "accel", "stars": 3000, "delta": 2500, "text": "x"}
        assert is_viral_event(ev) is True

    def test_repo_normal_no_es_viral(self):
        ev = {"source": "github", "kind": "new", "stars": 1500, "delta": 1500, "text": "x"}
        assert is_viral_event(ev) is False
        assert has_viral_event([ev]) is False

    def test_evento_no_github_no_es_viral(self):
        ev = {"source": "arena", "kind": "top1", "text": "x"}
        assert is_viral_event(ev) is False


class TestCooldown:
    async def test_segundo_cambio_en_cooldown_no_spamea_pero_se_guarda(self, tmp_path, monkeypatch):
        monkeypatch.setattr("src.config.ALERT_COOLDOWN_HOURS", 24)
        fetch_results = {"arena": {"status": "ok", "models": _models(swap_top=True)}}
        updater, bot, fetcher = _make_updater(tmp_path, monkeypatch, fetch_results, old_snapshot=OLD)

        res1 = await updater.check_and_update()
        assert res1["changes_detected"] is True
        assert len(bot.sent) == 1
        assert updater.db.get_state("last_broadcast_at")

        # Segundo cambio distinto dentro del cooldown: no debe enviar otro mensaje.
        models2 = _models()
        models2[0]["rank"], models2[2]["rank"] = 3, 1  # model-2 sube al nº1
        fetcher.results = {"arena": {"status": "ok", "models": models2}}
        res2 = await updater.check_and_update()
        assert res2["changes_detected"] is False
        assert res2.get("broadcast_skipped") == "cooldown"
        assert "digest diario" in res2["message"]
        assert len(bot.sent) == 1, "el cooldown debe evitar el segundo mensaje"
        assert len(updater.db.get_changes(days=1)) >= 2, "el cambio debe guardarse para /hoy"

    async def test_repo_viral_avisa_al_instante_aun_en_cooldown(self, tmp_path, monkeypatch):
        monkeypatch.setattr("src.config.ALERT_COOLDOWN_HOURS", 24)
        fetch_results = {"arena": {"status": "ok", "models": _models(swap_top=True)}}
        updater, bot, fetcher = _make_updater(tmp_path, monkeypatch, fetch_results, old_snapshot=OLD)

        await updater.check_and_update()
        assert len(bot.sent) == 1

        # En cooldown llega un repo viral + un cambio menor de ranking:
        # solo debe enviarse el viral.
        models2 = _models()
        models2[0]["rank"], models2[2]["rank"] = 3, 1
        fetcher.results = {"arena": {"status": "ok", "models": models2}}
        updater.db.set_state("last_broadcast_at", utc_now_iso())  # cooldown activo
        # Simula trending viral para el siguiente check
        async def viral_trending():
            return _trending([{"full_name": "viral/repo", "stars": 15000, "description": "IA viral"}])

        monkeypatch.setattr("src.updater.fetch_trending", viral_trending)
        res2 = await updater.check_and_update()
        assert res2["changes_detected"] is True
        assert len(bot.sent) == 2
        assert "viral/repo" in bot.sent[-1]["text"]
        assert "model-2" not in bot.sent[-1]["text"], "el cambio de ranking debe quedar para el digest"

    async def test_cooldown_cero_restaura_avisos_instantaneos(self, tmp_path, monkeypatch):
        monkeypatch.setattr("src.config.ALERT_COOLDOWN_HOURS", 0)
        fetch_results = {"arena": {"status": "ok", "models": _models(swap_top=True)}}
        updater, bot, fetcher = _make_updater(tmp_path, monkeypatch, fetch_results, old_snapshot=OLD)

        await updater.check_and_update()
        assert len(bot.sent) == 1

        models2 = _models()
        models2[0]["rank"], models2[2]["rank"] = 3, 1
        fetcher.results = {"arena": {"status": "ok", "models": models2}}
        res2 = await updater.check_and_update()
        assert res2["changes_detected"] is True
        assert len(bot.sent) == 2

    def test_error_repetido_no_spamea_al_admin(self, tmp_path, monkeypatch):
        monkeypatch.setattr("src.updater.Database", lambda: Database(str(tmp_path / "err.db")))
        updater = DataUpdater(bot=FakeBot(), brain=FakeBrain())
        boom, otro = "Error en actualización: boom", "Error en actualización: otro"
        assert updater._should_notify_error(boom) is True
        # Sin entrega confirmada no se marca: se reintenta en el siguiente fallo.
        assert updater._should_notify_error(boom) is True
        updater._mark_error_notified(boom)
        assert updater._should_notify_error(boom) is False
        # Errores alternados no reinician el cooldown del primero.
        assert updater._should_notify_error(otro) is True
        updater._mark_error_notified(otro)
        assert updater._should_notify_error(boom) is False
        assert updater._should_notify_error(otro) is False


class TestViralNewRepo:
    def test_repo_nuevo_mediano_no_salta_cooldown(self):
        from src.detector import detect_changes

        old = {"generated_at": "x", "sources": {"github": {"status": "ok", "items": []}}}
        new = {
            "generated_at": "y",
            "sources": {"github": {"status": "ok", "items": [{"full_name": "mid/repo", "stars": 5000}]}},
        }
        events = [e for e in detect_changes(old, new) if e.get("source") == "github"]
        assert events, "debe detectarse el repo nuevo >1k"
        assert not any(is_viral_event(e) for e in events)
