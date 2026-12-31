"""Pruebas del webhook de Telegram sin credenciales ni salida a Telegram."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

import src.main as main_module
from src.keepalive import create_flask_app
from src.webhook import SECRET_HEADER, WEBHOOK_BRIDGE_KEY, WEBHOOK_PATH, WebhookBridge

SECRET = "test-secret-value"
UPDATE = {
    "update_id": 1,
    "message": {
        "message_id": 7,
        "date": 1700000000,
        "chat": {"id": -100123, "type": "supergroup", "title": "G"},
        "text": "hola",
    },
}


def _bridge(loop=None):
    app = SimpleNamespace(bot=None, update_queue=Mock())
    loop = loop or Mock()
    return WebhookBridge(app, SECRET, loop), app, loop


def test_bridge_rejects_wrong_or_missing_secret():
    bridge, _, _ = _bridge()
    body = json.dumps(UPDATE).encode()
    assert bridge.handle({SECRET_HEADER: "nope"}, body) == 403
    assert bridge.handle({}, body) == 403


@pytest.mark.parametrize("body", [b"not json", b"[]", b"null"])
def test_bridge_rejects_bad_json(body):
    bridge, _, _ = _bridge()
    assert bridge.handle({SECRET_HEADER: SECRET}, body) == 400


def test_bridge_enqueues_valid_update_thread_safely():
    bridge, app, loop = _bridge()
    status = bridge.handle({SECRET_HEADER: SECRET}, json.dumps(UPDATE).encode())
    assert status == 200
    loop.call_soon_threadsafe.assert_called_once()
    func, update = loop.call_soon_threadsafe.call_args.args
    assert func is app.update_queue.put_nowait
    assert update.update_id == 1
    assert update.message.text == "hola"


def test_bridge_returns_503_when_loop_closed():
    loop = Mock()
    loop.call_soon_threadsafe.side_effect = RuntimeError("Event loop is closed")
    bridge, _, _ = _bridge(loop)
    assert bridge.handle({SECRET_HEADER: SECRET}, json.dumps(UPDATE).encode()) == 503


def test_flask_webhook_route_validates_and_enqueues(monkeypatch):
    app = create_flask_app()
    app.config["TESTING"] = True
    client = app.test_client()
    body = json.dumps(UPDATE).encode()

    assert client.post(WEBHOOK_PATH, data=body).status_code == 503

    loop = Mock()
    bridge, _, _ = _bridge(loop)
    app.config[WEBHOOK_BRIDGE_KEY] = bridge
    assert client.post(WEBHOOK_PATH, data=body).status_code == 403
    response = client.post(WEBHOOK_PATH, data=body, headers={SECRET_HEADER: SECRET})
    assert response.status_code == 200
    loop.call_soon_threadsafe.assert_called_once()

    assert client.post(WEBHOOK_PATH, data=b"x" * 1_000_001).status_code == 413


def test_health_waits_for_webhook_registration(monkeypatch):
    import src.keepalive as keepalive

    monkeypatch.setattr(keepalive, "WEBHOOK_MODE", True)
    app = create_flask_app()
    app.config["TESTING"] = True
    client = app.test_client()
    assert client.get("/health").status_code == 503
    app.config[WEBHOOK_BRIDGE_KEY] = object()
    assert client.get("/health").status_code == 200


def _fake_application():
    app = Mock()
    app.initialize = AsyncMock()
    app.start = AsyncMock()
    app.stop = AsyncMock()
    app.shutdown = AsyncMock()
    app.post_init = AsyncMock()
    app.post_shutdown = AsyncMock()
    app.bot.set_webhook = AsyncMock(return_value=True)
    return app


async def _wait_until_ready(http_app):
    for _ in range(100):
        if WEBHOOK_BRIDGE_KEY in http_app.config:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("El webhook no se activó")


def test_run_webhook_registers_and_cleans_up():
    app = _fake_application()
    http_app = SimpleNamespace(config={})

    async def scenario():
        task = asyncio.create_task(
            main_module._run_webhook(app, http_app, "https://bot.example.com/", SECRET)
        )
        await _wait_until_ready(http_app)
        assert isinstance(http_app.config[WEBHOOK_BRIDGE_KEY], WebhookBridge)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    kwargs = app.bot.set_webhook.call_args.kwargs
    assert kwargs["url"] == "https://bot.example.com" + WEBHOOK_PATH
    assert kwargs["secret_token"] == SECRET
    assert kwargs["allowed_updates"] == main_module.Update.ALL_TYPES
    assert kwargs["drop_pending_updates"] is False
    app.post_init.assert_awaited_once_with(app)
    app.post_shutdown.assert_awaited_once_with(app)
    app.stop.assert_awaited_once()
    app.shutdown.assert_awaited_once()
    assert WEBHOOK_BRIDGE_KEY not in http_app.config


def test_run_webhook_retries_initialize(monkeypatch):
    app = _fake_application()
    app.initialize = AsyncMock(side_effect=[RuntimeError("network down"), None])
    http_app = SimpleNamespace(config={})
    monkeypatch.setattr(main_module, "_wait_or_stop", AsyncMock())

    async def scenario():
        task = asyncio.create_task(main_module._run_webhook(app, http_app, "https://bot.example.com", SECRET))
        await _wait_until_ready(http_app)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert app.initialize.await_count == 2


def test_no_self_ping_is_registered():
    import src.keepalive as keepalive

    assert not hasattr(keepalive, "self_ping")


async def test_webhook_post_init_disables_scheduled_jobs(monkeypatch):
    from src.bot import jobs

    monkeypatch.setattr(jobs, "WEBHOOK_MODE", True)
    monkeypatch.setattr(jobs, "ADMIN_CHAT_ID", None)
    app = SimpleNamespace(
        bot_data={},
        bot=SimpleNamespace(set_my_commands=AsyncMock()),
        job_queue=Mock(),
    )
    await jobs.post_init(app)
    app.job_queue.run_repeating.assert_not_called()
    app.job_queue.run_daily.assert_not_called()


def test_main_uses_webhook_when_public_url(monkeypatch):
    app = Mock()
    monkeypatch.setattr(main_module, "TELEGRAM_TOKEN", "123456:TEST-TOKEN")
    monkeypatch.setattr(main_module, "APP_MODE", "bot")
    monkeypatch.setattr(main_module, "WEBHOOK_MODE", True)
    monkeypatch.setattr(main_module, "PUBLIC_URL", "https://bot.example.com")
    monkeypatch.setattr(main_module, "build_application", lambda: app)
    monkeypatch.setattr(main_module, "run_flask", lambda: None)

    class FakeThread:
        def __init__(self, *args, **kwargs):
            pass

        def start(self):
            pass

    monkeypatch.setattr(main_module.threading, "Thread", FakeThread)
    calls = []

    async def fake_run(app_, http_app, url, secret):
        calls.append((app_, url, secret))

    monkeypatch.setattr(main_module, "_run_webhook", fake_run)
    main_module.main()

    assert calls == [(app, "https://bot.example.com", main_module.WEBHOOK_SECRET)]
    app.run_polling.assert_not_called()
