"""Pruebas del reporte diario programado por GitHub Actions."""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import src.daily_report as report


class StateDB:
    def __init__(self):
        self.values = {}

    def get_state(self, key):
        return self.values.get(key)

    def set_state(self, key, value):
        self.values[key] = value


class FakeBot:
    def __init__(self, token):
        self.token = token

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None


def _setup(monkeypatch, delivered=2):
    db = StateDB()
    monkeypatch.setattr(report, "TELEGRAM_TOKEN", "test-token")
    monkeypatch.setattr(report, "DAILY_BRIEF_HOUR", 9)
    build = AsyncMock(return_value="briefing")
    deliver = AsyncMock(return_value=delivered)
    dependencies = (SimpleNamespace(db=db), FakeBot, build, deliver)
    monkeypatch.setattr(report, "_load_dependencies", lambda: dependencies)
    return db, build, deliver


async def test_not_due_does_not_call_llm_or_telegram(monkeypatch):
    db, build, deliver = _setup(monkeypatch)
    result = await report.run_daily_report(
        if_due=True,
        now=datetime(2026, 12, 31, 8, 59, tzinfo=timezone.utc),
    )
    assert result["skipped"] is True
    assert result["reason"] == "not_due"
    build.assert_not_awaited()
    deliver.assert_not_awaited()
    assert db.values == {}


async def test_due_report_is_sent_only_once_per_day(monkeypatch):
    db, build, deliver = _setup(monkeypatch)
    now = datetime(2026, 12, 31, 9, 0, tzinfo=timezone.utc)
    first = await report.run_daily_report(if_due=True, now=now)
    assert first["success"] is True
    assert first["delivered"] == 2
    assert db.values[report.REPORT_DATE_KEY] == "2026-12-31"
    assert build.await_count == 1
    assert deliver.await_count == 1

    second = await report.run_daily_report(if_due=True, now=now.replace(hour=10))
    assert second["skipped"] is True
    assert second["reason"] == "already_sent"
    assert build.await_count == 1
    assert deliver.await_count == 1


async def test_failed_delivery_is_retried_next_cron(monkeypatch):
    db, _, deliver = _setup(monkeypatch, delivered=0)
    result = await report.run_daily_report(
        if_due=True,
        now=datetime(2026, 12, 31, 9, 0, tzinfo=timezone.utc),
    )
    assert result["success"] is False
    assert result["delivered"] == 0
    assert report.REPORT_DATE_KEY not in db.values
    assert deliver.await_count == 1


async def test_force_ignores_due_guard(monkeypatch):
    db, build, _ = _setup(monkeypatch)
    result = await report.run_daily_report(
        if_due=True,
        force=True,
        now=datetime(2026, 12, 31, 2, 0, tzinfo=timezone.utc),
    )
    assert result["success"] is True
    build.assert_awaited_once()
    assert db.values[report.REPORT_DATE_KEY] == "2026-12-31"
