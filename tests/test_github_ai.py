"""GitHub: búsqueda de repos de IA >1k★ (ventana de 7 días, filtro por keywords) y OpenRouter catálogo."""

import json

import httpx

from src import trending as trending_mod
from src.db import Database
from src.trending import fetch_github_trending, is_ai_repo
from src.updater import DataUpdater
from src.validator import validate_source


def _gh_item(name, stars, description="", topics=None):
    return {
        "full_name": name,
        "stargazers_count": stars,
        "description": description,
        "topics": topics or [],
        "html_url": f"https://github.com/{name}",
        "created_at": "2026-11-28T00:00:00Z",
    }


# Muestra real (GitHub Search, últimos 7 días, >1k★) capturada el 2026-12-01.
REAL_SAMPLE = [
    _gh_item("alesha-pro/llm.asm", 4541, "Qwen3-0.6B inference (12 KB), bare-metal bootable OS", ["llm", "transformer"]),
    _gh_item("nexu-io/opengame", 4505, "The Super Game Agent — ship your first game with AI", ["ai-agents", "claude-code"]),
    _gh_item("Reukix/Reloc", 4464, "iOS accessory-level location simulator(iAP2 / MFi-v3 / NMEA)"),
    _gh_item("QuixiAI/nvdriver", 3760, ""),
    _gh_item(
        "sol1560/Captae",
        1654,
        "Local media downloader and library for macOS, Windows and Linux, with a browser extension "
        "and an MCP server for AI assistants",
        ["browser-extension", "downloader", "mcp", "yt-dlp"],
    ),
    _gh_item("gokayfem/glsl-studies", 1054, "454 procedural graphics studies in GLSL", ["glsl", "procedural-generation"]),
]


class _FakeResp:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status

    def json(self):
        return self._payload


def _fake_client(payload, status=200, captured=None):
    class _Client:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, url, params=None):
            if captured is not None:
                captured.append(params or {})
            return _FakeResp(payload, status)

    return _Client


class TestIsAiRepo:
    def test_topics_o_nombre_de_ia_cuentan(self):
        assert is_ai_repo({"full_name": "a/llm.asm", "description": "", "topics": []})
        assert is_ai_repo({"full_name": "a/game", "description": "", "topics": ["ai-agents"]})

    def test_descripcion_con_termino_fuerte(self):
        assert is_ai_repo({"full_name": "a/x", "description": "Fast local LLM server"})

    def test_descripcion_con_dos_terminos_debiles(self):
        assert is_ai_repo({"full_name": "a/x", "description": "An open-source AI agent for the terminal"})

    def test_mencion_suelta_de_ai_no_basta(self):
        repo = {"full_name": "sol1560/Captae", "description": REAL_SAMPLE[4]["description"], "topics": ["mcp"]}
        assert not is_ai_repo(repo)

    def test_sin_falsos_positivos_por_subcadenas(self):
        # "maintain", "email", "html" contienen "ai"/"ml" pero no son tokens de IA.
        assert not is_ai_repo({"full_name": "a/mailer", "description": "Maintain your email HTML templates"})


class TestFetchGithubTrending:
    async def test_filtra_repos_de_ia_de_la_muestra_real(self, monkeypatch):
        captured: list[dict] = []
        payload = {"total_count": len(REAL_SAMPLE), "items": REAL_SAMPLE}
        monkeypatch.setattr(trending_mod.httpx, "AsyncClient", _fake_client(payload, captured=captured))
        res = await fetch_github_trending()
        assert res["status"] == "ok"
        assert [r["full_name"] for r in res["items"]] == ["alesha-pro/llm.asm", "nexu-io/opengame"]
        q = captured[0]["q"]
        assert "topic:ai" not in q, "topic:ai devolvía 0 resultados casi siempre"
        assert "stars:>1000" in q
        assert res["window_days"] == 7

    async def test_semana_sin_repos_de_ia_es_valida_no_stale(self, monkeypatch):
        payload = {"total_count": 0, "items": []}
        monkeypatch.setattr(trending_mod.httpx, "AsyncClient", _fake_client(payload))
        res = await fetch_github_trending()
        assert res["status"] == "ok"
        assert res["items"] == []
        assert validate_source("github", res) == []

    async def test_rate_limit_es_error(self, monkeypatch):
        import pytest

        monkeypatch.setattr(trending_mod.httpx, "AsyncClient", _fake_client({"message": "rate"}, status=403))
        with pytest.raises(trending_mod.TrendingError):
            await fetch_github_trending()

    async def test_error_de_red_es_error(self, monkeypatch):
        import pytest

        class _Boom:
            def __init__(self, *a, **k):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def get(self, *a, **k):
                raise httpx.ConnectError("sin red")

        monkeypatch.setattr(trending_mod.httpx, "AsyncClient", _Boom)
        with pytest.raises(trending_mod.TrendingError):
            await fetch_github_trending()


def test_validator_hn_vacio_sigue_siendo_error():
    assert validate_source("hackernews", {"status": "ok", "items": []})


class TestOpenRouterCatalogRefresh:
    async def test_catalogo_se_refresca_aunque_el_ranking_falle(self, tmp_path, monkeypatch):
        monkeypatch.setattr("src.updater.Database", lambda: Database(str(tmp_path / "or.db")))
        old_free = [{"id": "old/free:free", "name": "Old Free", "context_length": 32000}]
        new_free = [{"id": "new/free:free", "name": "New Free", "context_length": 32000}]
        old_snapshot = {
            "generated_at": "2026-11-11T00:00:00",
            "sources": {
                "arena": {
                    "status": "ok",
                    "models": [{"rank": i + 1, "model": f"m-{i}", "score": 1400 - i} for i in range(10)],
                },
                "openrouter": {
                    "status": "ok",
                    "models": [{"rank": i + 1, "model": f"or-{i}"} for i in range(6)],
                    "free_models": old_free,
                    "recent_models": [],
                },
            },
        }

        class _Fetcher:
            async def fetch_all(self):
                return {
                    "arena": old_snapshot["sources"]["arena"],
                    "openrouter": {
                        "status": "error",
                        "error": "OpenRouter: solo 0 filas parseadas",
                        "free_models": new_free,
                        "recent_models": [{"id": "new/model"}],
                    },
                }

        async def _no_trending():
            return {}

        monkeypatch.setattr("src.updater.DataFetcher", lambda: _Fetcher())
        monkeypatch.setattr("src.updater.fetch_trending", _no_trending)
        monkeypatch.setattr("src.updater.TELEGRAM_TOKEN", "")
        updater = DataUpdater(bot=None, brain=object())
        updater.output_path = str(tmp_path / "rankings.json")
        with open(updater.output_path, "w", encoding="utf-8") as f:
            json.dump(old_snapshot, f)

        await updater.check_and_update()
        with open(updater.output_path, encoding="utf-8") as f:
            snap = json.load(f)
        orr = snap["sources"]["openrouter"]
        assert orr["status"] == "stale", "el ranking sigue marcado como stale (honesto)"
        assert len(orr["models"]) == 6, "se conserva el último ranking válido"
        assert orr["free_models"] == new_free, "el catálogo gratis se refresca"
        assert orr.get("catalog_refreshed_at")

    async def test_catalogo_vacio_tambien_reemplaza(self, tmp_path, monkeypatch):
        """Una lista vacía del catálogo es válida: retira modelos que ya no son gratis."""
        monkeypatch.setattr("src.updater.Database", lambda: Database(str(tmp_path / "or2.db")))
        old_snapshot = {
            "generated_at": "2026-11-11T00:00:00",
            "sources": {
                "arena": {"status": "ok", "models": [{"rank": i + 1, "model": f"m-{i}"} for i in range(10)]},
                "openrouter": {
                    "status": "ok",
                    "models": [{"rank": i + 1, "model": f"or-{i}"} for i in range(6)],
                    "free_models": [{"id": "gone:free"}],
                },
            },
        }

        class _Fetcher:
            async def fetch_all(self):
                return {
                    "arena": old_snapshot["sources"]["arena"],
                    "openrouter": {"status": "error", "error": "x", "free_models": [], "recent_models": []},
                }

        async def _no_trending():
            return {}

        monkeypatch.setattr("src.updater.DataFetcher", lambda: _Fetcher())
        monkeypatch.setattr("src.updater.fetch_trending", _no_trending)
        monkeypatch.setattr("src.updater.TELEGRAM_TOKEN", "")
        updater = DataUpdater(bot=None, brain=object())
        updater.output_path = str(tmp_path / "rankings.json")
        with open(updater.output_path, "w", encoding="utf-8") as f:
            json.dump(old_snapshot, f)
        await updater.check_and_update()
        with open(updater.output_path, encoding="utf-8") as f:
            snap = json.load(f)
        assert snap["sources"]["openrouter"]["free_models"] == []


class TestReviewFixes:
    def test_terminos_ambiguos_solos_no_bastan(self):
        assert not is_ai_repo({"full_name": "a/x", "description": "LoRa mesh radio firmware for ESP32"})
        assert not is_ai_repo({"full_name": "a/x", "description": "Babel transformer plugins for JSX"})
        # Pero combinados con otro término sí: "LoRA fine-tuning" (fuerte) o "diffusion model inference".
        assert is_ai_repo({"full_name": "a/x", "description": "LoRA fine-tuning toolkit"})
        assert is_ai_repo({"full_name": "a/x", "description": "Fast diffusion inference"})

    async def test_respuesta_no_parseable_es_error(self, monkeypatch):
        import pytest

        payload = {"items": [{"sin": "full_name"}]}
        monkeypatch.setattr(trending_mod.httpx, "AsyncClient", _fake_client(payload))
        with pytest.raises(trending_mod.TrendingError):
            await fetch_github_trending()

    async def test_pagina_hasta_encontrar_repos_de_ia(self, monkeypatch):
        page1 = [_gh_item(f"x/tool{i}", 5000 - i, "Generic CLI tool") for i in range(100)]
        page2 = [_gh_item("y/agentic-llm", 1500, "", ["llm"])]
        captured: list[dict] = []

        class _Client:
            def __init__(self, *a, **k):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def get(self, url, params=None):
                captured.append(params)
                items = page1 if params["page"] == 1 else page2
                return _FakeResp({"items": items})

        monkeypatch.setattr(trending_mod.httpx, "AsyncClient", _Client)
        res = await fetch_github_trending()
        assert [p["page"] for p in captured] == [1, 2]
        assert [r["full_name"] for r in res["items"]] == ["y/agentic-llm"]


def test_free_models_nuevos_se_detectan_con_ranking_stale():
    from src.detector import detect_changes

    old = {"generated_at": "a", "sources": {"openrouter": {
        "status": "stale", "models": [], "free_models": [{"id": "old:free", "context_length": 128000}]}}}
    new = {"generated_at": "b", "sources": {"openrouter": {
        "status": "stale", "models": [], "catalog_refreshed_at": "b",
        "free_models": [{"id": "brand-new:free", "name": "Brand New", "context_length": 128000}]}}}
    events = detect_changes(old, new)
    assert any(e["category"] == "free" and "Brand New" in e["text"] for e in events)
    # Sin catálogo refrescado no se inventan eventos desde un payload stale.
    new["sources"]["openrouter"].pop("catalog_refreshed_at")
    assert detect_changes(old, new) == []


async def test_fallo_en_pagina_posterior_es_error(monkeypatch):
    import pytest

    page1 = [_gh_item(f"x/tool{i}", 5000 - i, "Generic CLI tool") for i in range(100)]

    class _Client:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, url, params=None):
            if params["page"] == 1:
                return _FakeResp({"items": page1})
            return _FakeResp({"message": "rate limit"}, status=403)

    monkeypatch.setattr(trending_mod.httpx, "AsyncClient", _Client)
    with pytest.raises(trending_mod.TrendingError):
        await fetch_github_trending()


def test_free_models_baseline_vacio_alerta_y_sin_catalogo_previo_no():
    from src.detector import _diff_free_models

    new = {"free_models": [{"id": "n:free", "name": "N", "context_length": 128000}]}
    assert _diff_free_models({"free_models": []}, new), "baseline vacío válido → alerta"
    assert _diff_free_models({}, new) == [], "sin catálogo previo → no alertar de golpe"
