"""El estado operativo del webhook debe reflejar el cron, no solo su proceso local."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

from src.bot import admin, common


async def test_status_prefers_shared_cron_telemetry(monkeypatch):
    shared = {
        "runtime:last_update_check": "2026-12-31T09:00:00",
        "runtime:last_update_message": "Sin cambios detectados",
    }
    db = SimpleNamespace(
        get_changes=lambda _days: [],
        get_subscriber_prefs=lambda _chat_id: {"alerts": "all"},
        is_subscriber=lambda _chat_id: False,
        list_subscribers=lambda: [],
        get_state=lambda key: shared.get(key),
        turso_health=lambda: {"configured": True, "reachable": True, "readable": True, "writable": True},
    )
    monkeypatch.setattr(common, "db", db)
    monkeypatch.setattr(common, "load_snapshot", AsyncMock(return_value=None))
    monkeypatch.setattr(common.brain, "check_health", lambda: (True, "Gemini configurado"))
    monkeypatch.setattr(admin, "WEBHOOK_MODE", True)
    monkeypatch.setattr(admin, "TAVILY_API_KEY", None)
    monkeypatch.setattr(admin, "PUBLIC_CHANNEL_ID", None)
    monkeypatch.setitem(admin.RUNTIME_STATE, "last_update_check", "2026-12-31T08:00:00")
    monkeypatch.setitem(admin.RUNTIME_STATE, "last_update_message", "estado local")

    update = SimpleNamespace(
        effective_chat=SimpleNamespace(id=123),
        message=SimpleNamespace(reply_text=AsyncMock()),
    )
    await admin.status(update, SimpleNamespace(bot_data={}))

    text = update.message.reply_text.await_args.args[0]
    assert "2026-12-31 09:00" in text
    assert "Sin cambios detectados" in text
    assert "GitHub Actions (horario)" in text
    assert "estado local" not in text
