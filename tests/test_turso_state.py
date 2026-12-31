"""Reglas de autoría de Turso cuando coexisten SQLite local y despliegue remoto."""

import json

from src.db import Database


def test_empty_remote_snapshot_does_not_fall_back_to_local(tmp_path, monkeypatch):
    db = Database(str(tmp_path / "state.db"))
    db.save_snapshot({"generated_at": "2026-12-30T00:00:00", "sources": {}})
    db._turso_endpoint = "https://example.turso.io/v2/pipeline"
    monkeypatch.setattr(db, "_turso_exec", lambda _sql, _params=(): [])

    assert db.get_latest_snapshot() is None


def test_empty_remote_snapshot_is_seeded_once_from_json(tmp_path, monkeypatch):
    db = Database(str(tmp_path / "state.db"))
    db.save_snapshot({"generated_at": "2026-12-29T00:00:00", "sources": {}})
    db._turso_endpoint = "https://example.turso.io/v2/pipeline"
    monkeypatch.setattr(db, "_turso_exec", lambda _sql, _params=(): [])
    batches = []
    monkeypatch.setattr(db, "_turso_batch", lambda statements: batches.append(statements) or [])
    seed = tmp_path / "rankings.json"
    seed_data = {"generated_at": "2026-12-31T00:00:00", "sources": {}}
    seed.write_text(json.dumps(seed_data), encoding="utf-8")

    result = db.get_or_seed_latest_snapshot(json_path=str(seed))

    assert result["data"] == seed_data
    assert len(batches) == 1
    assert batches[0][0][0].startswith("INSERT INTO snapshots")


def test_empty_remote_seed_prefers_newer_sqlite_snapshot(tmp_path, monkeypatch):
    db = Database(str(tmp_path / "state.db"))
    newer = {"generated_at": "2026-12-31T00:00:00", "sources": {"arena": {"status": "ok"}}}
    db.save_snapshot(newer)
    db._turso_endpoint = "https://example.turso.io/v2/pipeline"
    monkeypatch.setattr(db, "_turso_exec", lambda _sql, _params=(): [])
    batches = []
    monkeypatch.setattr(db, "_turso_batch", lambda statements: batches.append(statements) or [])
    seed = tmp_path / "rankings.json"
    seed.write_text(
        json.dumps({"generated_at": "2026-12-30T00:00:00", "sources": {}}),
        encoding="utf-8",
    )

    result = db.get_or_seed_latest_snapshot(json_path=str(seed))

    assert result["data"]["generated_at"] == newer["generated_at"]
    assert len(batches) == 1
    assert json.loads(batches[0][0][1][1])["generated_at"] == newer["generated_at"]
    with db._connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0] == 1


def test_remote_error_uses_json_fallback_without_remote_write(tmp_path, monkeypatch):
    db = Database(str(tmp_path / "state.db"))
    db._turso_endpoint = "https://example.turso.io/v2/pipeline"
    monkeypatch.setattr(db, "_turso_exec", lambda _sql, _params=(): None)

    def unexpected_remote_write(_statements):
        raise AssertionError("No se debe escribir a Turso cuando el fallback ya falló")

    monkeypatch.setattr(db, "_turso_batch", unexpected_remote_write)
    seed = tmp_path / "rankings.json"
    seed_data = {"generated_at": "2026-12-31T00:00:00", "sources": {}}
    seed.write_text(json.dumps(seed_data), encoding="utf-8")

    result = db.get_or_seed_latest_snapshot(json_path=str(seed))

    assert result["data"] == seed_data
    with db._connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0] == 1


def test_local_json_does_not_overwrite_existing_remote_snapshot(tmp_path, monkeypatch):
    db = Database(str(tmp_path / "state.db"))
    db._turso_endpoint = "https://example.turso.io/v2/pipeline"
    remote_data = {"generated_at": "2026-12-30T00:00:00", "sources": {}}
    remote_row = [("2026-12-30T00:00:00", json.dumps(remote_data))]
    monkeypatch.setattr(
        db,
        "_turso_exec",
        lambda sql, _params=(): remote_row if sql.startswith("SELECT created_at") else None,
    )
    batches = []
    monkeypatch.setattr(db, "_turso_batch", lambda statements: batches.append(statements) or [])
    seed = tmp_path / "rankings.json"
    seed.write_text(
        json.dumps({"generated_at": "2026-12-31T00:00:00", "sources": {}}),
        encoding="utf-8",
    )

    result = db.get_or_seed_latest_snapshot(json_path=str(seed))

    assert result["data"]["generated_at"] == "2026-12-30T00:00:00"
    assert batches == []
