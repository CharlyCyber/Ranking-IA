"""Utilidades del bot: splitting de mensajes, jobs, comandos, admin y voz.

Cada parche apunta al módulo que posee el nombre: los singletons compartidos
(``db``, ``load_snapshot``…) se parchean en ``src.bot.common``.
"""

import pytest

import src.main as m
from src.bot import admin, briefings, chat, commands, common, jobs


class TestSplitMessage:
    def test_mensaje_corto_intacto(self):
        assert common.split_message("hola") == ["hola"]

    def test_menaje_largo_se_parte(self):
        text = ("párrafo largo. " * 400).strip() + "\n\n" + "segundo párrafo"
        chunks = common.split_message(text, limit=4000)
        assert all(len(c) <= 4000 for c in chunks)
        assert len(chunks) > 1

    def test_piezas_forman_el_original(self):
        original = ("línea de contenido. " * 500).strip()
        chunks = common.split_message(original, limit=1000)
        assert " ".join(chunks).replace(" ", "") == original.replace(" ", "")

    def test_parrafo_gigante_corte_duro(self):
        chunks = common.split_message("x" * 9000, limit=4000)
        assert all(len(c) <= 4000 for c in chunks)
        assert "".join(chunks) == "x" * 9000


class TestStripHtml:
    def test_quita_etiquetas_y_decodifica(self):
        assert common._strip_html("<b>Hola</b> &amp; <i>mundo</i>") == "Hola & mundo"


class TestHourlySchedule:
    async def test_post_init_registra_revision_cada_1_hora(self):
        from types import SimpleNamespace

        assert jobs.UPDATE_INTERVAL_MINUTES >= 1
        repeating_jobs = {}

        def record_repeating(cb, interval, first, name):
            repeating_jobs[name] = {"interval": interval, "first": first}

        async def noop_commands(*args, **kwargs):
            return None

        app = SimpleNamespace(
            bot_data={},
            bot=SimpleNamespace(set_my_commands=noop_commands),
            job_queue=SimpleNamespace(
                run_repeating=record_repeating,
                run_daily=lambda *a, **k: None,
            ),
        )
        await jobs.post_init(app)
        assert repeating_jobs["periodic_update"]["interval"] == max(60, jobs.UPDATE_INTERVAL_MINUTES * 60)

    async def test_post_init_registra_weekly_digest_dominical(self):
        from types import SimpleNamespace

        daily_jobs = {}

        def record_daily(cb, time, name=None, days=None):
            daily_jobs[name] = {"time": time, "days": days}

        async def noop_commands(*args, **kwargs):
            return None

        app = SimpleNamespace(
            bot_data={},
            bot=SimpleNamespace(set_my_commands=noop_commands),
            job_queue=SimpleNamespace(
                run_repeating=lambda *a, **k: None,
                run_daily=record_daily,
            ),
        )
        await jobs.post_init(app)
        assert "daily_briefing" in daily_jobs
        assert daily_jobs["weekly_digest"]["days"] == (0,)


class TestWatchAndWeeklyCommands:
    async def test_seguir_y_dejar_comandos(self, tmp_path, monkeypatch):
        from types import SimpleNamespace

        from src.db import Database

        test_db = Database(str(tmp_path / "watch.db"))
        monkeypatch.setattr(common, "db", test_db)
        replies = []

        async def fake_reply(text, parse_mode=None, reply_markup=None):
            replies.append(text)

        upd = SimpleNamespace(
            effective_chat=SimpleNamespace(id=321),
            message=SimpleNamespace(reply_text=fake_reply),
        )
        await commands.seguir_cmd(upd, SimpleNamespace(args=["claude"]))
        assert test_db.get_watched_models("321") == ["claude"]
        assert "vigilas" in replies[-1]

        await commands.dejar_cmd(upd, SimpleNamespace(args=["claude"]))
        assert test_db.get_watched_models("321") == []
        assert "vacía" in replies[-1]

    async def test_semanal_sin_cambios_muestra_resumen_tranquilo(self, tmp_path, monkeypatch):
        from types import SimpleNamespace

        from src.db import Database

        test_db = Database(str(tmp_path / "weekly.db"))
        monkeypatch.setattr(common, "db", test_db)

        async def fake_load():
            return {
                "generated_at": "2026-11-10T12:00:00",
                "sources": {
                    "arena": {"status": "ok", "models": [{"rank": 1, "model": "Gemini 4", "score": 1520, "category": "Text"}]}
                },
            }

        monkeypatch.setattr(common, "load_snapshot", fake_load)
        sent = []

        async def fake_send(chat_id, text, parse_mode=None, reply_markup=None):
            sent.append(text)

        upd = SimpleNamespace(effective_chat=SimpleNamespace(id=654))
        ctx = SimpleNamespace(bot=SimpleNamespace(send_message=fake_send))
        await briefings.semanal_cmd(upd, ctx)
        assert len(sent) == 1
        assert "Resumen Semanal" in sent[0]
        assert "Semana tranquila" in sent[0]
        assert "Gemini 4" in sent[0]

    def test_ensure_chromium_omite_con_disable_playwright(self, monkeypatch):
        monkeypatch.setattr(m, "DISABLE_PLAYWRIGHT", True)
        m.RUNTIME_STATE["chromium_ready"] = True
        m.ensure_chromium()
        assert m.RUNTIME_STATE["chromium_ready"] is False


class TestDiagnosticCommands:
    async def test_testalerta_requiere_admin(self, monkeypatch):
        from types import SimpleNamespace

        monkeypatch.setattr(common, "ADMIN_CHAT_ID", "12345")
        replies = []

        async def fake_reply(text, parse_mode=None):
            replies.append(text)

        upd = SimpleNamespace(
            effective_chat=SimpleNamespace(id=999),
            message=SimpleNamespace(reply_text=fake_reply),
        )
        await admin.test_alerta(upd, SimpleNamespace(bot=SimpleNamespace()))
        assert len(replies) == 1
        assert "administrador" in replies[0]

    async def test_testalerta_admin_envia_diagnostico(self, tmp_path, monkeypatch):
        from types import SimpleNamespace

        from src.db import Database

        test_db = Database(str(tmp_path / "diag.db"))
        monkeypatch.setattr(common, "db", test_db)
        monkeypatch.setattr(common, "ADMIN_CHAT_ID", "12345")
        monkeypatch.setattr(admin, "PUBLIC_CHANNEL_ID", None)
        replies = []

        async def fake_reply(text, parse_mode=None):
            replies.append(text)

        upd = SimpleNamespace(
            effective_chat=SimpleNamespace(id=12345),
            message=SimpleNamespace(reply_text=fake_reply),
        )
        await admin.test_alerta(upd, SimpleNamespace(bot=SimpleNamespace()))
        assert len(replies) == 1
        assert "Alerta de Prueba Enviada" in replies[0]
        assert test_db.is_subscriber("12345") is True




class TestAdminIdentity:
    def test_uses_user_id_not_group_chat_id(self, monkeypatch):
        monkeypatch.setattr(common, "ADMIN_USER_ID", "12345")
        monkeypatch.setattr(common, "ADMIN_CHAT_ID", "-100987654321")
        assert common.is_admin(12345) is True
        assert common.is_admin(-100987654321) is False


class TestVoiceHandler:
    @pytest.fixture(autouse=True)
    def _quota_ok(self, monkeypatch):
        async def ok(update, user_id):
            return True

        monkeypatch.setattr(chat, "_check_chat_quota", ok)

    def _fake_update(self, replies, media_file_size=1000):
        from types import SimpleNamespace

        voice = SimpleNamespace(file_id="fid", file_size=media_file_size, mime_type="audio/ogg")

        async def fake_reply(text, parse_mode=None, reply_markup=None):
            replies.append(text)

        message = SimpleNamespace(reply_text=fake_reply, voice=voice, audio=None)
        upd = SimpleNamespace(
            message=message,
            effective_user=SimpleNamespace(id=42),
            effective_chat=SimpleNamespace(id=42),
        )
        return upd

    def _fake_context(self, downloaded=b"audio-bytes"):
        from types import SimpleNamespace

        class FakeFile:
            async def download_as_bytearray(self):
                return bytearray(downloaded)

        async def fake_get_file(file_id):
            assert file_id == "fid"
            return FakeFile()

        async def fake_chat_action(chat_id, action):
            return None

        return SimpleNamespace(bot=SimpleNamespace(get_file=fake_get_file, send_chat_action=fake_chat_action))

    async def test_nota_de_voz_se_transcribe_y_se_enruta_al_chat(self, monkeypatch):
        monkeypatch.setattr(chat, "transcription_available", lambda: True)
        monkeypatch.setattr(chat, "transcribe_audio", lambda data, filename, mime: "¿cuál es el top 1?")
        routed = []

        async def fake_answer(update, context, text, **kw):
            routed.append(text)

        monkeypatch.setattr(chat, "_answer_open_query", fake_answer)
        replies = []
        upd = self._fake_update(replies)

        await chat.handle_voice_message(upd, self._fake_context())

        assert routed == ["¿cuál es el top 1?"]
        assert any("Entendí" in r for r in replies)

    async def test_nota_de_voz_sin_proveedor_avisa_sin_transcribir(self, monkeypatch):
        monkeypatch.setattr(chat, "transcription_available", lambda: False)
        called = []
        monkeypatch.setattr(chat, "transcribe_audio", lambda *a: called.append(a) or "texto")
        routed = []

        async def fake_answer(update, context, text, **kw):
            routed.append(text)

        monkeypatch.setattr(chat, "_answer_open_query", fake_answer)
        replies = []
        upd = self._fake_update(replies)

        await chat.handle_voice_message(upd, self._fake_context())

        assert called == []
        assert routed == []
        assert any("GROQ_API_KEY" in r for r in replies)

    async def test_nota_de_voz_inaudible_avisa_y_no_enruta(self, monkeypatch):
        monkeypatch.setattr(chat, "transcription_available", lambda: True)
        monkeypatch.setattr(chat, "transcribe_audio", lambda *a: None)
        routed = []

        async def fake_answer(update, context, text, **kw):
            routed.append(text)

        monkeypatch.setattr(chat, "_answer_open_query", fake_answer)
        replies = []
        upd = self._fake_update(replies)

        await chat.handle_voice_message(upd, self._fake_context())

        assert routed == []
        assert any("No pude entender" in r for r in replies)

    async def test_audio_excesivo_avisa_y_no_descarga(self, monkeypatch):
        monkeypatch.setattr(chat, "transcription_available", lambda: True)
        routed = []

        async def fake_answer(update, context, text, **kw):
            routed.append(text)

        monkeypatch.setattr(chat, "_answer_open_query", fake_answer)
        replies = []
        upd = self._fake_update(replies, media_file_size=chat.MAX_AUDIO_BYTES + 1)

        await chat.handle_voice_message(upd, self._fake_context())

        assert routed == []
        assert any("demasiado grande" in r for r in replies)


class TestVoiceQuotaAndLimits:
    """Fallos detectados en la revisión (heredados del main.py original)."""

    async def test_sin_cupo_no_descarga_ni_transcribe(self, monkeypatch):
        tv = TestVoiceHandler()
        monkeypatch.setattr(chat, "transcription_available", lambda: True)
        transcribed = []
        monkeypatch.setattr(chat, "transcribe_audio", lambda *a: transcribed.append(a) or "x")

        async def no_quota(update, user_id):
            return False

        monkeypatch.setattr(chat, "_check_chat_quota", no_quota)
        downloads = []
        ctx = tv._fake_context()
        real_get_file = ctx.bot.get_file

        async def spy_get_file(file_id):
            downloads.append(file_id)
            return await real_get_file(file_id)

        ctx.bot.get_file = spy_get_file
        await chat.handle_voice_message(tv._fake_update([]), ctx)
        assert transcribed == [] and downloads == []

    async def test_cuota_se_cobra_una_sola_vez(self, monkeypatch):
        tv = TestVoiceHandler()
        monkeypatch.setattr(chat, "transcription_available", lambda: True)
        monkeypatch.setattr(chat, "transcribe_audio", lambda *a: "¿top 1?")
        charges = []

        async def quota(update, user_id):
            charges.append(user_id)
            return False if len(charges) > 1 else True  # un segundo cobro cortaría la respuesta

        monkeypatch.setattr(chat, "_check_chat_quota", quota)
        answered = []

        async def fake_send_chat_action(**kw):
            answered.append("typing")
            raise RuntimeError("stop")  # basta con saber que pasó el control de cuota

        ctx = tv._fake_context()
        ctx.bot.send_chat_action = fake_send_chat_action
        try:
            await chat.handle_voice_message(tv._fake_update([]), ctx)
        except RuntimeError:
            pass
        assert charges == [42]
        assert answered, "con la cuota ya cobrada, la consulta llega al LLM"

    async def test_audio_entre_20_y_25_mb_se_rechaza_antes_de_descargar(self, monkeypatch):
        tv = TestVoiceHandler()
        monkeypatch.setattr(chat, "transcription_available", lambda: True)
        replies = []
        upd = tv._fake_update(replies, media_file_size=22 * 1024 * 1024)
        await chat.handle_voice_message(upd, tv._fake_context())
        assert any("20 MB" in r for r in replies)


class TestApplicationWiring:
    """Tras dividir main.py en src/bot/: todos los handlers siguen registrados."""

    def test_build_application_registra_todos_los_handlers(self, monkeypatch):
        from telegram.ext import CallbackQueryHandler, CommandHandler, InlineQueryHandler, MessageHandler

        monkeypatch.setattr(m, "TELEGRAM_TOKEN", "123456:TEST-TOKEN")
        app = m.build_application()  # no contacta con Telegram hasta run_polling()
        handlers = [h for group in app.handlers.values() for h in group]
        commands = {c for h in handlers if isinstance(h, CommandHandler) for c in h.commands}
        assert commands == {
            "start", "menu", "subscribe", "alertas", "seguir", "dejar", "unsubscribe", "buscar",
            "semanal", "chart", "status", "testalerta", "forceupdate", "hoy", "olvidar",
        }
        assert sum(isinstance(h, CallbackQueryHandler) for h in handlers) == 1
        assert sum(isinstance(h, InlineQueryHandler) for h in handlers) == 1
        assert sum(isinstance(h, MessageHandler) for h in handlers) == 2  # texto libre + voz/audio
        assert app.error_handlers, "error_handler registrado"
        assert app.post_init is not None
