"""Capa de persistencia: SQLite local (WAL concurrente) + sincronización opcional Turso Cloud.

- Sin configuración extra: usa SQLite local en ``data/rankings.db`` con ``journal_mode=WAL``.
- Con ``TURSO_DATABASE_URL`` y ``TURSO_AUTH_TOKEN``: replica lecturas/escrituras contra
  Turso (libSQL Serverless gratuito) vía HTTP ``/v2/pipeline`` sin dependencias nativas,
  evitando perder suscriptores o histórico en despliegues con disco efímero.
"""

import json
import logging
import os
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx

from src.config import RETIRED_SOURCES, TURSO_AUTH_TOKEN, TURSO_DATABASE_URL

logger = logging.getLogger(__name__)
_ORIG_HTTPX_POST = httpx.post

DB_PATH = os.path.join("data", "rankings.db")
DEFAULT_PREFS = {"alerts": "all", "daily_brief": True}


def utc_now_iso() -> str:
    """Timestamp UTC canónico ISO-8601 (ordenable lexicográficamente en SQLite)."""
    return datetime.now(timezone.utc).replace(tzinfo=None).isoformat()


def _normalize_turso_url(url: str) -> str:
    if not url:
        return ""
    if url.startswith("libsql://"):
        url = "https://" + url[len("libsql://") :]
    return url.rstrip("/") + "/v2/pipeline"



def strip_retired_sources(data):
    """Quita ``RETIRED_SOURCES`` del snapshot (sin mutar el original)."""
    if not isinstance(data, dict) or not isinstance(data.get("sources"), dict):
        return data
    if not RETIRED_SOURCES.intersection(data["sources"]):
        return data
    return {**data, "sources": {k: v for k, v in data["sources"].items() if k not in RETIRED_SOURCES}}

class Database:
    def __init__(self, db_path: str = DB_PATH, turso_url: str | None = None, turso_token: str | None = None):
        self.db_path = db_path
        # Solo usar Turso global cuando se instancia sobre la ruta por defecto (no en tests con tmp_path)
        use_global_turso = db_path == DB_PATH and turso_url is None
        raw_url = turso_url if turso_url is not None else (TURSO_DATABASE_URL if use_global_turso else "")
        raw_tok = turso_token if turso_token is not None else (TURSO_AUTH_TOKEN if use_global_turso else "")
        self._turso_endpoint = _normalize_turso_url(raw_url) if raw_url and raw_tok else ""
        self._turso_token = raw_tok if self._turso_endpoint else ""
        self._turso_client: httpx.Client | None = None
        self._turso_lock = threading.Lock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        parent = os.path.dirname(self.db_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=15.0)
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _turso_args(self, params: tuple) -> list[dict]:
        args = []
        for p in params:
            if p is None:
                args.append({"type": "null"})
            elif isinstance(p, bool):
                args.append({"type": "integer", "value": "1" if p else "0"})
            elif isinstance(p, int):
                args.append({"type": "integer", "value": str(p)})
            elif isinstance(p, float):
                args.append({"type": "float", "value": p})
            else:
                args.append({"type": "text", "value": str(p)})
        return args

    def _turso_batch(self, statements: list[tuple[str, tuple]]) -> list[list[tuple]] | None:
        """Ejecuta una lista de consultas en Turso en 1 sola petición HTTP Pipeline."""
        if not self._turso_endpoint or not statements:
            return None
        requests_list = [
            {"type": "execute", "stmt": {"sql": sql, "args": self._turso_args(params)}}
            for sql, params in statements
        ]
        requests_list.append({"type": "close"})
        try:
            headers = {"Authorization": f"Bearer {self._turso_token}"}
            payload = {"requests": requests_list}
            if httpx.post is not _ORIG_HTTPX_POST:
                resp = httpx.post(self._turso_endpoint, headers=headers, json=payload, timeout=10.0)
            else:
                with self._turso_lock:
                    if self._turso_client is None or self._turso_client.is_closed:
                        self._turso_client = httpx.Client(timeout=10.0)
                    resp = self._turso_client.post(self._turso_endpoint, headers=headers, json=payload)
            resp.raise_for_status()
            body = resp.json()
            results = body.get("results") or []
            all_rows: list[list[tuple]] = []
            for item in results[: len(statements)]:
                if item.get("type") == "error":
                    err_msg = ((item.get("error") or {}).get("message")) or str(item)
                    raise RuntimeError(f"Turso SQL error: {err_msg}")
                res = item.get("response") or {}
                rows_raw = (res.get("result") or {}).get("rows") or []
                parsed_rows: list[tuple] = []
                for row in rows_raw:
                    converted = []
                    for cell in row:
                        ctype = cell.get("type")
                        val = cell.get("value")
                        if ctype == "null":
                            converted.append(None)
                        elif ctype == "integer":
                            converted.append(int(val))
                        elif ctype == "float":
                            converted.append(float(val))
                        else:
                            converted.append(val)
                    parsed_rows.append(tuple(converted))
                all_rows.append(parsed_rows)
            return all_rows
        except Exception as exc:  # noqa: BLE001 - fallback transparente a SQLite local
            logger.warning("Turso HTTP API falló (%s); usando SQLite local.", exc)
            return None

    def _turso_exec(self, sql: str, params: tuple = ()) -> list[tuple] | None:
        """Ejecuta una consulta en Turso vía HTTP Pipeline API. Devuelve filas o None si falla."""
        batch = self._turso_batch([(sql, params)])
        if batch is None:
            return None
        return batch[0] if batch else []

    def turso_health(self) -> dict[str, bool]:
        """Comprueba acceso autenticado y un ciclo efímero de escritura/lectura/borrado."""
        state = {"configured": bool(self._turso_endpoint), "reachable": False, "readable": False, "writable": False}
        if not self._turso_endpoint:
            return state

        state["reachable"] = self._turso_exec("SELECT 1") == [(1,)]
        if not state["reachable"]:
            return state

        key = f"__healthcheck__:{uuid4().hex}"
        value = uuid4().hex
        now = utc_now_iso()
        batch = self._turso_batch(
            [
                ("INSERT INTO app_state (key, value, updated_at) VALUES (?, ?, ?)", (key, value, now)),
                ("SELECT value FROM app_state WHERE key = ?", (key,)),
                ("DELETE FROM app_state WHERE key = ?", (key,)),
            ]
        )
        if batch is not None and len(batch) == 3:
            state["readable"] = batch[1] == [(value,)]
            state["writable"] = state["readable"] and batch[2] == []
        return state

    def _init_db(self) -> None:
        ddl_statements = [
            """
            CREATE TABLE IF NOT EXISTS snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                data TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_snapshots_created ON snapshots(created_at)",
            """
            CREATE TABLE IF NOT EXISTS changes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                detected_at TEXT NOT NULL,
                summary TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS subscribers (
                chat_id TEXT PRIMARY KEY,
                created_at TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 1,
                preferences TEXT NOT NULL DEFAULT '{}'
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS repo_stars (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                full_name TEXT NOT NULL,
                stars INTEGER NOT NULL,
                observed_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_repo_stars_name ON repo_stars(full_name, id)",
            """
            CREATE TABLE IF NOT EXISTS briefing_cache (
                cache_key TEXT PRIMARY KEY,
                content TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS elo_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                observed_at TEXT NOT NULL,
                source TEXT NOT NULL,
                category TEXT NOT NULL,
                model TEXT NOT NULL,
                value REAL NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_elo_history_lookup ON elo_history(source, category, observed_at)",
            """
            CREATE TABLE IF NOT EXISTS app_state (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS usage_limits (
                limit_key TEXT PRIMARY KEY,
                window_started REAL NOT NULL,
                used INTEGER NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS chat_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_chat_messages_chat_id ON chat_messages(chat_id, id)",
        ]
        with self._connect() as conn:
            for ddl in ddl_statements:
                conn.execute(ddl)
            # Migración suave si la tabla subscribers ya existía sin columna preferences
            cols = {r[1] for r in conn.execute("PRAGMA table_info(subscribers)").fetchall()}
            if "preferences" not in cols:
                conn.execute("ALTER TABLE subscribers ADD COLUMN preferences TEXT NOT NULL DEFAULT '{}'")
            conn.commit()

        if self._turso_endpoint:
            self._turso_batch([(ddl, ()) for ddl in ddl_statements])
            t_cols = self._turso_exec("PRAGMA table_info(subscribers)")
            if t_cols is not None and not any(len(r) > 1 and r[1] == "preferences" for r in t_cols):
                self._turso_exec("ALTER TABLE subscribers ADD COLUMN preferences TEXT NOT NULL DEFAULT '{}'")

    # --------------------------------------------------------------- snapshots

    @staticmethod
    def _extract_elo_rows(data: dict, observed_at: str) -> list[tuple[str, str, str, str, float]]:
        """Extrae series compactas (top-15 por fuente/categoría) para gráficas rápidas."""
        sources = data.get("sources") if isinstance(data, dict) else None
        if not isinstance(sources, dict):
            return []
        rows: list[tuple[str, str, str, str, float]] = []
        per_bucket: dict[tuple[str, str], int] = {}
        for source, payload in sources.items():
            if not isinstance(payload, dict) or payload.get("status") not in ("ok", "stale"):
                continue
            models = payload.get("models")
            if not isinstance(models, list):
                continue
            for m in models:
                if not isinstance(m, dict) or not m.get("model"):
                    continue
                val = m.get("score", m.get("tokens_week"))
                if not isinstance(val, (int, float)) or isinstance(val, bool):
                    continue
                cat = str(m.get("category") or "default")
                bucket = (str(source), cat)
                count = per_bucket.get(bucket, 0)
                if count >= 15:
                    continue
                per_bucket[bucket] = count + 1
                rows.append((observed_at, str(source), cat, str(m["model"]), float(val)))
        return rows

    def save_snapshot(self, data: dict) -> None:
        now = utc_now_iso()
        serialized = json.dumps(data, ensure_ascii=False)
        sql = "INSERT INTO snapshots (created_at, data) VALUES (?, ?)"
        elo_rows = self._extract_elo_rows(data, now)
        elo_sql = "INSERT INTO elo_history (observed_at, source, category, model, value) VALUES (?, ?, ?, ?, ?)"
        with self._connect() as conn:
            conn.execute(sql, (now, serialized))
            if elo_rows:
                conn.executemany(elo_sql, elo_rows)
            conn.commit()
        if self._turso_endpoint:
            stmts: list[tuple[str, tuple]] = [(sql, (now, serialized))]
            stmts.extend((elo_sql, row) for row in elo_rows[:120])
            self._turso_batch(stmts)

    def _get_remote_latest_snapshot(self) -> tuple[dict | None, bool]:
        """Devuelve ``(snapshot,reachable)``; una lista vacía es una base válida y vacía."""
        sql = "SELECT created_at, data FROM snapshots ORDER BY id DESC LIMIT 1"
        remote = self._turso_exec(sql)
        if remote is None:
            return None, False
        if not remote:
            return None, True
        return {"created_at": remote[0][0], "data": strip_retired_sources(json.loads(remote[0][1]))}, True

    def get_latest_snapshot(self) -> dict | None:
        if self._turso_endpoint:
            remote, reachable = self._get_remote_latest_snapshot()
            if reachable:
                return remote
        # Sin Turso o ante un error de red se mantiene el fallback SQLite legacy.
        return self._get_local_latest_snapshot()

    def _get_local_latest_snapshot(self) -> dict | None:
        """Lee SQLite directamente para el seed inicial, sin fallback en lecturas remotas."""
        sql = "SELECT created_at, data FROM snapshots ORDER BY id DESC LIMIT 1"
        with self._connect() as conn:
            row = conn.execute(sql).fetchone()
        if not row:
            return None
        return {"created_at": row[0], "data": strip_retired_sources(json.loads(row[1]))}

    @staticmethod
    def _snapshot_timestamp(snapshot: dict | None) -> str:
        if not snapshot:
            return ""
        data = snapshot.get("data") or {}
        return str(data.get("generated_at") or snapshot.get("created_at") or "")

    def _store_snapshot(self, data: dict, created: str, *, write_local: bool, write_remote: bool = True) -> None:
        """Persiste un snapshot de inicialización en los destinos solicitados."""
        serialized = json.dumps(data, ensure_ascii=False)
        sql = "INSERT INTO snapshots (created_at, data) VALUES (?, ?)"
        elo_rows = self._extract_elo_rows(data, created)
        elo_sql = "INSERT INTO elo_history (observed_at, source, category, model, value) VALUES (?, ?, ?, ?, ?)"
        if write_local:
            with self._connect() as conn:
                conn.execute(sql, (created, serialized))
                if elo_rows:
                    conn.executemany(elo_sql, elo_rows)
                conn.commit()
        if self._turso_endpoint and write_remote:
            stmts: list[tuple[str, tuple]] = [(sql, (created, serialized))]
            stmts.extend((elo_sql, row) for row in elo_rows[:120])
            self._turso_batch(stmts)

    def get_or_seed_latest_snapshot(self, json_path: str = os.path.join("data", "rankings.json")) -> dict | None:
        """Devuelve el último snapshot e inicializa una base remota vacía.

        Un snapshot remoto existente siempre tiene prioridad. Si Turso está vacío,
        el primer seed compara SQLite local y JSON y conserva el más reciente. Ante
        un error de red se conserva el fallback SQLite/JSON, sin escribir a Turso.
        """
        remote_snap = None
        remote_reachable = False
        if self._turso_endpoint:
            remote_snap, remote_reachable = self._get_remote_latest_snapshot()
            if remote_reachable and remote_snap is not None:
                return remote_snap

        local_snap = self._get_local_latest_snapshot()
        seed_data: dict | None = None
        # En una base vacía sí hay que considerar JSON aunque exista SQLite. Con
        # error de red y SQLite disponible se conserva el fallback legacy sin
        # intentar una escritura remota que ya sabemos que fallará.
        should_read_json = json_path and os.path.exists(json_path) and (
            (self._turso_endpoint and remote_reachable)
            or local_snap is None
            or (not self._turso_endpoint and self.db_path == DB_PATH)
        )
        if should_read_json:
            try:
                with open(json_path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict) and loaded:
                    seed_data = strip_retired_sources(loaded)
            except (OSError, json.JSONDecodeError) as exc:
                logger.warning("No se pudo leer %s: %s", json_path, exc)

        seed_ts = str(seed_data.get("generated_at") or "") if seed_data is not None else ""
        json_candidate = (
            {"created_at": seed_ts or utc_now_iso(), "data": seed_data}
            if seed_data is not None
            else None
        )
        chosen = local_snap
        if json_candidate is not None and (
            chosen is None
            or (
                seed_ts
                and self._snapshot_timestamp(json_candidate) > self._snapshot_timestamp(chosen)
            )
        ):
            chosen = json_candidate
        if chosen is None:
            return None

        created = self._snapshot_timestamp(chosen) or chosen.get("created_at") or utc_now_iso()
        if self._turso_endpoint and remote_reachable:
            # Base remota vacía: si el ganador es JSON también se actualiza el
            # SQLite local; si ganó SQLite, solo se copia esa fila a Turso.
            self._store_snapshot(chosen["data"], created, write_local=chosen is json_candidate)
        elif chosen is json_candidate:
            # Sin Turso o con error de red: solo se sincroniza el fallback local.
            self._store_snapshot(chosen["data"], created, write_local=True, write_remote=False)
        return {"created_at": created, "data": chosen["data"]}

    def get_elo_series(
        self,
        source: str = "arena",
        category: str | None = None,
        days: int = 30,
        limit: int = 8,
    ) -> dict[str, list]:
        """Devuelve series temporales compactas desde elo_history sin leer snapshots JSON completos."""
        if source in RETIRED_SOURCES:
            return {}
        if source == "arena" and not category:
            category = "Text"
        cutoff = (datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days)).isoformat()
        if category:
            sql = (
                "SELECT observed_at, model, value FROM elo_history "
                "WHERE source = ? AND category = ? AND observed_at >= ? ORDER BY id ASC"
            )
            params: tuple = (source, category, cutoff)
        else:
            sql = (
                "SELECT observed_at, model, value FROM elo_history "
                "WHERE source = ? AND observed_at >= ? ORDER BY id ASC"
            )
            params = (source, cutoff)

        rows = self._turso_exec(sql, params)
        if rows is None:
            with self._connect() as conn:
                rows = conn.execute(sql, params).fetchall()

        series: dict[str, list] = {}
        for ts, model, raw_val in rows:
            try:
                fval = float(raw_val)
            except (TypeError, ValueError):
                continue
            val = int(fval) if fval.is_integer() else round(fval, 2)
            series.setdefault(str(model), []).append([str(ts), val])

        if not series:
            return {}
        ranked = sorted(series.items(), key=lambda kv: kv[1][-1][1], reverse=True)[:limit]
        return {name: points for name, points in ranked}

    def get_snapshots(self, days: int = 30) -> list[dict]:
        cutoff = (datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days)).isoformat()
        sql = "SELECT created_at, data FROM snapshots WHERE created_at >= ? ORDER BY id DESC"
        remote = self._turso_exec(sql, (cutoff,))
        if remote is not None:
            return [{"created_at": r[0], "data": strip_retired_sources(json.loads(r[1]))} for r in remote]
        with self._connect() as conn:
            rows = conn.execute(sql, (cutoff,)).fetchall()
            return [{"created_at": r[0], "data": strip_retired_sources(json.loads(r[1]))} for r in rows]

    # ----------------------------------------------------------------- changes

    def save_change(self, summary: str) -> None:
        now = utc_now_iso()
        sql = "INSERT INTO changes (detected_at, summary) VALUES (?, ?)"
        with self._connect() as conn:
            conn.execute(sql, (now, summary))
            conn.commit()
        self._turso_exec(sql, (now, summary))

    def get_changes(self, days: int = 30) -> list[dict]:
        cutoff = (datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days)).isoformat()
        sql = "SELECT detected_at, summary FROM changes WHERE detected_at >= ? ORDER BY id DESC"
        remote = self._turso_exec(sql, (cutoff,))
        if remote is not None:
            return [{"detected_at": r[0], "summary": r[1]} for r in remote]
        with self._connect() as conn:
            rows = conn.execute(sql, (cutoff,)).fetchall()
            return [{"detected_at": r[0], "summary": r[1]} for r in rows]

    # ------------------------------------------------------------- subscribers

    def add_subscriber(self, chat_id: str | int) -> None:
        cid = str(chat_id)
        now = utc_now_iso()
        default_prefs = json.dumps(DEFAULT_PREFS, ensure_ascii=False)
        sql = (
            "INSERT INTO subscribers (chat_id, created_at, active, preferences) VALUES (?, ?, 1, ?) "
            "ON CONFLICT(chat_id) DO UPDATE SET active = 1"
        )
        with self._connect() as conn:
            conn.execute(sql, (cid, now, default_prefs))
            conn.commit()
        self._turso_exec(sql, (cid, now, default_prefs))

    def ensure_subscriber(self, chat_id: str | int) -> None:
        """Registra un suscriptor por defecto solo si no existe aún (respeta /unsubscribe)."""
        cid = str(chat_id).strip()
        if not cid or cid == "None":
            return
        now = utc_now_iso()
        default_prefs = json.dumps(DEFAULT_PREFS, ensure_ascii=False)
        sql = "INSERT OR IGNORE INTO subscribers (chat_id, created_at, active, preferences) VALUES (?, ?, 1, ?)"
        with self._connect() as conn:
            conn.execute(sql, (cid, now, default_prefs))
            conn.commit()
        self._turso_exec(sql, (cid, now, default_prefs))

    def remove_subscriber(self, chat_id: str | int) -> None:
        cid = str(chat_id)
        sql = "UPDATE subscribers SET active = 0 WHERE chat_id = ?"
        with self._connect() as conn:
            conn.execute(sql, (cid,))
            conn.commit()
        self._turso_exec(sql, (cid,))

    def is_subscriber(self, chat_id: str | int) -> bool:
        cid = str(chat_id)
        sql = "SELECT active FROM subscribers WHERE chat_id = ?"
        remote = self._turso_exec(sql, (cid,))
        if remote is not None:
            return bool(remote and remote[0][0])
        with self._connect() as conn:
            row = conn.execute(sql, (cid,)).fetchone()
            return bool(row and row[0])

    def get_subscriber_prefs(self, chat_id: str | int) -> dict:
        cid = str(chat_id)
        sql = "SELECT preferences FROM subscribers WHERE chat_id = ?"
        raw = None
        remote = self._turso_exec(sql, (cid,))
        if remote is not None:
            if remote:
                raw = remote[0][0]
        else:
            with self._connect() as conn:
                row = conn.execute(sql, (cid,)).fetchone()
                if row:
                    raw = row[0]
        prefs = dict(DEFAULT_PREFS)
        if raw:
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    prefs.update(parsed)
            except json.JSONDecodeError:
                pass
        return prefs

    def set_subscriber_prefs(self, chat_id: str | int, updates: dict) -> dict:
        self.add_subscriber(chat_id)
        prefs = self.get_subscriber_prefs(chat_id)
        for key, value in updates.items():
            if value is None:
                prefs.pop(key, None)
            else:
                prefs[key] = value
        serialized = json.dumps(prefs, ensure_ascii=False)
        sql = "UPDATE subscribers SET preferences = ? WHERE chat_id = ?"
        cid = str(chat_id)
        with self._connect() as conn:
            conn.execute(sql, (serialized, cid))
            conn.commit()
        self._turso_exec(sql, (serialized, cid))
        return prefs

    def get_watched_models(self, chat_id: str | int) -> list[str]:
        prefs = self.get_subscriber_prefs(chat_id)
        raw = prefs.get("watch_models")
        if not isinstance(raw, list):
            return []
        return [str(m).strip() for m in raw if str(m).strip()]

    def add_watched_model(self, chat_id: str | int, model_query: str) -> list[str]:
        term = " ".join((model_query or "").split())[:60]
        current = self.get_watched_models(chat_id)
        if not term:
            return current
        if not any(w.lower() == term.lower() for w in current):
            current = (current + [term])[:10]
            self.set_subscriber_prefs(chat_id, {"watch_models": current})
        else:
            self.add_subscriber(chat_id)
        return current

    def remove_watched_model(self, chat_id: str | int, model_query: str) -> list[str]:
        term = " ".join((model_query or "").split()).lower()
        current = self.get_watched_models(chat_id)
        if not term or not current:
            return current
        if term in ("all", "todo", "todos", "*"):
            updated: list[str] = []
        else:
            updated = [w for w in current if w.lower() != term]
        self.set_subscriber_prefs(chat_id, {"watch_models": updated if updated else None})
        return updated

    def list_subscribers(self) -> list[str]:
        sql = "SELECT chat_id FROM subscribers WHERE active = 1"
        remote = self._turso_exec(sql)
        if remote is not None:
            return [str(r[0]) for r in remote]
        with self._connect() as conn:
            rows = conn.execute(sql).fetchall()
            return [str(r[0]) for r in rows]

    def list_subscribers_with_prefs(self) -> list[dict]:
        sql = "SELECT chat_id, preferences FROM subscribers WHERE active = 1"
        rows = self._turso_exec(sql)
        if rows is None:
            with self._connect() as conn:
                rows = conn.execute(sql).fetchall()
        result = []
        for cid, raw in rows:
            prefs = dict(DEFAULT_PREFS)
            if raw:
                try:
                    parsed = json.loads(raw)
                    if isinstance(parsed, dict):
                        prefs.update(parsed)
                except json.JSONDecodeError:
                    pass
            result.append({"chat_id": str(cid), "preferences": prefs})
        return result

    # -------------------------------------------------------------- repo_stars

    def save_repo_stars(self, repos: list[dict]) -> None:
        """Registra la observación de estrellas de los repos de tendencia."""
        now = utc_now_iso()
        entries = [(r["full_name"], int(r.get("stars", 0)), now) for r in repos if r.get("full_name")]
        if not entries:
            return
        with self._connect() as conn:
            conn.executemany(
                "INSERT INTO repo_stars (full_name, stars, observed_at) VALUES (?, ?, ?)",
                entries,
            )
            conn.commit()
        if self._turso_endpoint:
            self._turso_batch(
                [
                    (
                        "INSERT INTO repo_stars (full_name, stars, observed_at) VALUES (?, ?, ?)",
                        (full_name, stars, ts),
                    )
                    for full_name, stars, ts in entries[:25]
                ]
            )

    def get_latest_repo_stars(self) -> dict[str, int]:
        """Último valor observado por repo."""
        sql = (
            "SELECT full_name, stars FROM repo_stars rs1 "
            "WHERE id = (SELECT MAX(id) FROM repo_stars rs2 WHERE rs2.full_name = rs1.full_name)"
        )
        remote = self._turso_exec(sql)
        if remote is not None:
            return {r[0]: int(r[1]) for r in remote}
        with self._connect() as conn:
            rows = conn.execute(sql).fetchall()
            return {r[0]: int(r[1]) for r in rows}

    def get_repo_stars_baseline(self, hours: int = 24) -> dict[str, int]:
        """Valor mínimo observado en la ventana reciente para detectar aceleración real."""
        cutoff = (datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=hours)).isoformat()
        sql = "SELECT full_name, MIN(stars) FROM repo_stars WHERE observed_at >= ? GROUP BY full_name"
        remote = self._turso_exec(sql, (cutoff,))
        if remote is not None:
            return {r[0]: int(r[1]) for r in remote}
        with self._connect() as conn:
            rows = conn.execute(sql, (cutoff,)).fetchall()
            return {r[0]: int(r[1]) for r in rows}

    # ---------------------------------------------------------- briefing_cache

    def get_briefing_cache(self, cache_key: str) -> str | None:
        if not cache_key:
            return None
        sql = "SELECT content FROM briefing_cache WHERE cache_key = ?"
        remote = self._turso_exec(sql, (cache_key,))
        if remote is not None:
            return str(remote[0][0]) if remote else None
        with self._connect() as conn:
            row = conn.execute(sql, (cache_key,)).fetchone()
            return str(row[0]) if row else None

    def save_briefing_cache(self, cache_key: str, content: str) -> None:
        if not cache_key or not content:
            return
        now = utc_now_iso()
        sql = "INSERT OR REPLACE INTO briefing_cache (cache_key, content, created_at) VALUES (?, ?, ?)"
        with self._connect() as conn:
            conn.execute(sql, (cache_key, content, now))
            conn.commit()
        self._turso_exec(sql, (cache_key, content, now))

    # -------------------------------------------------------------- usage limits

    def consume_limit(self, key: str, limit: int, window_seconds: int, now: float | None = None) -> bool:
        """Consume un cupo de forma atómica y persistente (Turso compartido o SQLite local)."""
        if not key or limit < 1 or window_seconds < 1:
            return False
        import time

        current = float(now if now is not None else time.time())
        sql = (
            "INSERT INTO usage_limits (limit_key, window_started, used) VALUES (?, ?, 1) "
            "ON CONFLICT(limit_key) DO UPDATE SET "
            "window_started = CASE WHEN usage_limits.window_started <= ? THEN excluded.window_started "
            "ELSE usage_limits.window_started END, "
            "used = CASE WHEN usage_limits.window_started <= ? THEN 1 ELSE usage_limits.used + 1 END "
            "RETURNING used"
        )
        params = (key, current, current - window_seconds, current - window_seconds)
        remote = self._turso_exec(sql, params)
        if remote:
            return int(remote[0][0]) <= limit
        if remote is None:
            with self._connect() as conn:
                row = conn.execute(sql, params).fetchone()
                conn.commit()
            return bool(row and int(row[0]) <= limit)
        # Un resultado vacío del servidor remoto no debe abrir el límite.
        return False

    def limit_used(self, key: str, window_seconds: int, now: float | None = None) -> int:
        """Lee el consumo actual de una ventana sin modificarla."""
        import time

        current = float(now if now is not None else time.time())
        sql = "SELECT window_started, used FROM usage_limits WHERE limit_key = ?"
        remote = self._turso_exec(sql, (key,))
        if remote is None:
            with self._connect() as conn:
                remote = conn.execute(sql, (key,)).fetchall()
        if not remote or float(remote[0][0]) <= current - window_seconds:
            return 0
        return int(remote[0][1])

    # ------------------------------------------------------------ chat history

    def get_chat_history(self, chat_id: str | int, limit: int = 10) -> list[dict[str, str]]:
        """Devuelve los últimos turnos, ordenados cronológicamente; nunca más de 20 mensajes."""
        safe_limit = max(0, min(int(limit), 20))
        if not safe_limit:
            return []
        sql = "SELECT role, content FROM chat_messages WHERE chat_id = ? ORDER BY id DESC LIMIT ?"
        params = (str(chat_id), safe_limit)
        rows = self._turso_exec(sql, params)
        if rows is None:
            with self._connect() as conn:
                rows = conn.execute(sql, params).fetchall()
        return [{"role": str(role), "content": str(content)} for role, content in reversed(rows or [])]

    def add_chat_message(self, chat_id: str | int, role: str, content: str) -> None:
        """Persiste un turno acotado; la limpieza global elimina conversaciones de más de 7 días."""
        safe_role = role if role in {"user", "assistant"} else "user"
        safe_content = str(content or "").strip()[:4000]
        if not safe_content:
            return
        now = utc_now_iso()
        sql = "INSERT INTO chat_messages (chat_id, role, content, created_at) VALUES (?, ?, ?, ?)"
        params = (str(chat_id), safe_role, safe_content, now)
        with self._connect() as conn:
            conn.execute(sql, params)
            # Mantiene un máximo de 20 mensajes por chat.
            conn.execute(
                "DELETE FROM chat_messages WHERE chat_id = ? AND id NOT IN "
                "(SELECT id FROM chat_messages WHERE chat_id = ? ORDER BY id DESC LIMIT 20)",
                (str(chat_id), str(chat_id)),
            )
            conn.commit()
        self._turso_exec(sql, params)
        if self._turso_endpoint:
            self._turso_exec(
                "DELETE FROM chat_messages WHERE chat_id = ? AND id NOT IN "
                "(SELECT id FROM chat_messages WHERE chat_id = ? ORDER BY id DESC LIMIT 20)",
                (str(chat_id), str(chat_id)),
            )

    def clear_chat_history(self, chat_id: str | int) -> None:
        sql = "DELETE FROM chat_messages WHERE chat_id = ?"
        params = (str(chat_id),)
        with self._connect() as conn:
            conn.execute(sql, params)
            conn.commit()
        self._turso_exec(sql, params)

    # -------------------------------------------------------------- app_state

    def get_state(self, key: str):
        """Lee un valor JSON/texto persistido en app_state (SQLite / Turso)."""
        if not key:
            return None
        sql = "SELECT value FROM app_state WHERE key = ?"
        raw = None
        remote = self._turso_exec(sql, (key,))
        if remote:
            raw = remote[0][0]
        elif remote is None:
            with self._connect() as conn:
                row = conn.execute(sql, (key,)).fetchone()
                if row:
                    raw = row[0]
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return raw

    def set_state(self, key: str, value) -> None:
        if not key:
            return
        now = utc_now_iso()
        serialized = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        sql = "INSERT OR REPLACE INTO app_state (key, value, updated_at) VALUES (?, ?, ?)"
        with self._connect() as conn:
            conn.execute(sql, (key, serialized, now))
            conn.commit()
        self._turso_exec(sql, (key, serialized, now))

    def cleanup_old_data(self, days: int = 31) -> None:
        cutoff = (datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days)).isoformat()
        brief_cutoff = (datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=3)).isoformat()
        chat_cutoff = (datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=7)).isoformat()
        usage_cutoff = datetime.now(timezone.utc).timestamp() - 2 * 86400
        with self._connect() as conn:
            conn.execute("DELETE FROM snapshots WHERE created_at < ?", (cutoff,))
            conn.execute("DELETE FROM changes WHERE detected_at < ?", (cutoff,))
            conn.execute("DELETE FROM repo_stars WHERE observed_at < ?", (cutoff,))
            conn.execute("DELETE FROM elo_history WHERE observed_at < ?", (cutoff,))
            conn.execute("DELETE FROM briefing_cache WHERE created_at < ?", (brief_cutoff,))
            conn.execute("DELETE FROM chat_messages WHERE created_at < ?", (chat_cutoff,))
            conn.execute("DELETE FROM usage_limits WHERE window_started < ?", (usage_cutoff,))
            conn.commit()
        if self._turso_endpoint:
            self._turso_batch(
                [
                    ("DELETE FROM snapshots WHERE created_at < ?", (cutoff,)),
                    ("DELETE FROM changes WHERE detected_at < ?", (cutoff,)),
                    ("DELETE FROM repo_stars WHERE observed_at < ?", (cutoff,)),
                    ("DELETE FROM elo_history WHERE observed_at < ?", (cutoff,)),
                    ("DELETE FROM briefing_cache WHERE created_at < ?", (brief_cutoff,)),
                    ("DELETE FROM chat_messages WHERE created_at < ?", (chat_cutoff,)),
                    ("DELETE FROM usage_limits WHERE window_started < ?", (usage_cutoff,)),
                ]
            )
