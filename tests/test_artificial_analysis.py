"""Artificial Analysis: parser, cuota (reutilización cada N h), integración y atribución. Sin red."""

import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest

import src.artificial_analysis as aa
from src.brain import build_context
from src.detector import detect_changes
from src.insights import AA_CREDIT, render_category_card, render_model_card_html, search_models
from src.parsers import ParseError, parse_artificial_analysis
from src.validator import validate_source

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)


def _item(i, index, name=None, **extra):
    """Elemento con la forma documentada de /api/v2/language/models/free."""
    return {
        "id": f"id-{i}",
        "name": name or f"Model {i}",
        "slug": f"model-{i}",
        "release_date": "2026-11-01",
        "model_creator": {"id": f"c-{i}", "name": f"Lab {i}", "color": "#000"},
        "evaluations": {"artificial_analysis_intelligence_index": index, "artificial_analysis_coding_index": None},
        "pricing": {"price_1m_input_tokens": 1.25, "price_1m_output_tokens": 10.0},
        "performance": {"median_output_tokens_per_second": 80},
        "performance_v3": {"mean_output_tokens_per_second": 62},
        **extra,
    }


def _page(items, has_more=False, page=1):
    return {
        "tier": "free",
        "pagination": {"page": page, "page_size": 200, "total_pages": 2 if has_more else 1, "has_more": has_more},
        "data": items,
    }


def _models_page(n=12, offset=0):
    return _page([_item(i + offset, 70 - i) for i in range(n)])


class TestParser:
    def test_ordena_por_indice_y_extrae_metricas(self):
        models = parse_artificial_analysis([_page([_item(1, 50), _item(2, 73.4, "GPT-X"), _item(3, 61)])])
        assert [m["model"] for m in models] == ["GPT-X", "Model 3", "Model 1"]
        top = models[0]
        assert top["rank"] == 1 and top["index"] == 73.4 and top["score"] == 73
        assert top["creator"] == "Lab 2"
        assert top["tokens_per_second"] == 62, "performance_v3 tiene prioridad"
        assert (top["prompt_per_m"], top["completion_per_m"]) == (1.25, 10.0)

    def test_empates_comparten_puesto(self):
        models = parse_artificial_analysis([_page([_item(1, 70, "B"), _item(2, 70, "A"), _item(3, 60)])])
        assert [(m["model"], m["rank"]) for m in models] == [("A", 1), ("B", 1), ("Model 3", 3)]

    def test_indice_null_se_ignora_y_no_es_cero(self):
        models = parse_artificial_analysis([_page([_item(1, None), _item(2, 40), _item(3, 30), _item(4, 20)])])
        assert "Model 1" not in [m["model"] for m in models]

    def test_paginas_sin_duplicados(self):
        models = parse_artificial_analysis([_page([_item(1, 80), _item(2, 70)]), _page([_item(2, 70), _item(3, 60)])])
        assert len(models) == 3

    def test_basura_lanza_error(self):
        with pytest.raises(ParseError):
            parse_artificial_analysis([{"error": "nope"}])
        with pytest.raises(ParseError):
            parse_artificial_analysis([_page([_item(1, 50)])])

    def test_salida_pasa_el_validador(self):
        models = parse_artificial_analysis([_models_page()])
        assert validate_source("artificialanalysis", {"status": "ok", "models": models}) == []


def _mock_http(monkeypatch, handler):
    calls = []
    real_client = httpx.AsyncClient

    def wrapped(request):
        calls.append(request)
        return handler(request)

    monkeypatch.setattr(aa.httpx, "AsyncClient", lambda **kw: real_client(transport=httpx.MockTransport(wrapped), **kw))
    return calls


class TestFetch:
    async def test_sin_clave_no_hay_fuente_ni_peticiones(self, monkeypatch):
        monkeypatch.setattr("src.config.ARTIFICIAL_ANALYSIS_API_KEY", None)
        calls = _mock_http(monkeypatch, lambda r: httpx.Response(200, json=_models_page()))
        assert await aa.fetch_artificial_analysis() is None
        assert calls == []

    async def test_descarga_con_clave_en_cabecera_y_endpoint_gratuito(self, monkeypatch):
        monkeypatch.setattr("src.config.ARTIFICIAL_ANALYSIS_API_KEY", "k-123")
        calls = _mock_http(monkeypatch, lambda r: httpx.Response(200, json=_models_page()))
        res = await aa.fetch_artificial_analysis(now=NOW)
        assert res["status"] == "ok" and len(res["models"]) == 12
        assert res["fetched_at"] == "2026-12-02T12:00:00"
        assert len(calls) == 1, "has_more=false: una sola petición"
        assert calls[0].headers["x-api-key"] == "k-123"
        assert calls[0].url.path == "/api/v2/language/models/free"

    async def test_reutiliza_captura_reciente_sin_gastar_cuota(self, monkeypatch):
        monkeypatch.setattr("src.config.ARTIFICIAL_ANALYSIS_API_KEY", "k")
        monkeypatch.setattr("src.config.AA_REFRESH_HOURS", 6)
        calls = _mock_http(monkeypatch, lambda r: httpx.Response(200, json=_models_page()))
        prev = {"status": "ok", "models": [{"rank": 1, "model": "x"}],
                "fetched_at": (NOW - timedelta(hours=5)).replace(tzinfo=None).isoformat()}
        res = await aa.fetch_artificial_analysis(prev, now=NOW)
        assert res["cached"] is True and res["models"] == prev["models"]
        assert calls == []

        prev["fetched_at"] = (NOW - timedelta(hours=7)).replace(tzinfo=None).isoformat()
        res = await aa.fetch_artificial_analysis(prev, now=NOW)
        assert "cached" not in res and len(calls) == 1

    async def test_stale_previo_se_reintenta(self, monkeypatch):
        monkeypatch.setattr("src.config.ARTIFICIAL_ANALYSIS_API_KEY", "k")
        calls = _mock_http(monkeypatch, lambda r: httpx.Response(200, json=_models_page()))
        prev = {"status": "stale", "models": [{"rank": 1, "model": "x"}], "fetched_at": NOW.isoformat()}
        await aa.fetch_artificial_analysis(prev, now=NOW)
        assert len(calls) == 1

    async def test_pagina_2_y_corte_en_max_pages(self, monkeypatch):
        monkeypatch.setattr("src.config.ARTIFICIAL_ANALYSIS_API_KEY", "k")

        def handler(request):
            page = int(request.url.params["page"])
            return httpx.Response(200, json=_page([_item(page * 100 + i, 50 - i) for i in range(6)], has_more=True))

        calls = _mock_http(monkeypatch, handler)
        res = await aa.fetch_artificial_analysis(now=NOW)
        assert res["status"] == "ok" and len(res["models"]) == 12
        assert len(calls) == aa.MAX_PAGES

    async def test_429_en_pagina_1_es_error(self, monkeypatch):
        monkeypatch.setattr("src.config.ARTIFICIAL_ANALYSIS_API_KEY", "k")
        _mock_http(monkeypatch, lambda r: httpx.Response(429, json={"error": "Rate limit"}))
        res = await aa.fetch_artificial_analysis(now=NOW)
        assert res["status"] == "error" and "429" in res["error"]

    async def test_429_en_pagina_2_se_usa_la_1(self, monkeypatch):
        monkeypatch.setattr("src.config.ARTIFICIAL_ANALYSIS_API_KEY", "k")

        def handler(request):
            if request.url.params["page"] == "1":
                return httpx.Response(200, json=_page([_item(i, 70 - i) for i in range(12)], has_more=True))
            return httpx.Response(429, json={"error": "Rate limit"})

        _mock_http(monkeypatch, handler)
        res = await aa.fetch_artificial_analysis(now=NOW)
        assert res["status"] == "ok" and len(res["models"]) == 12

    async def test_clave_invalida_no_filtra_la_clave(self, monkeypatch):
        monkeypatch.setattr("src.config.ARTIFICIAL_ANALYSIS_API_KEY", "secret-key-xyz")
        _mock_http(monkeypatch, lambda r: httpx.Response(401, json={"error": "Invalid API key"}))
        res = await aa.fetch_artificial_analysis(now=NOW)
        assert res["status"] == "error" and "401" in res["error"]
        assert "secret-key-xyz" not in json.dumps(res)


def _snap(models, **extra):
    return {"generated_at": "2026-12-02T12:00:00",
            "sources": {"artificialanalysis": {"status": "ok", "models": models,
                                               "fetched_at": "2026-12-02T10:00:00", **extra}}}


class TestDetector:
    def test_solo_noticias_de_cabeza_con_nombre_legible(self):
        base = parse_artificial_analysis([_models_page(20)])
        new = [dict(m) for m in base]
        # nuevo nº1 + un modelo de la cola que sube 6 puestos (ruido)
        new[0]["rank"], new[1]["rank"] = 2, 1
        new[18]["rank"] = 13
        events = detect_changes(_snap(base), _snap(new))
        kinds = {e["kind"] for e in events}
        assert "top1" in kinds
        assert "move" not in kinds, "sin alertas de movimientos para AA"
        top1 = next(e for e in events if e["kind"] == "top1")
        assert "Artificial Analysis" in top1["text"]


class TestVistas:
    def test_vista_inteligencia_con_metricas_y_atribucion(self):
        card = render_category_card(_snap(parse_artificial_analysis([_models_page()])), "intelligence")
        assert "Top 10 Inteligencia" in card
        assert "índice <code>70.0</code>" in card and "62 tok/s" in card and "$1.25 / $10.00" in card
        assert AA_CREDIT in card and "Medido: 2026-12-02" in card
        assert card.count("└─") == 10

    def test_vista_sin_datos(self):
        assert "no disponible" in render_category_card({"sources": {}}, "intelligence")

    def test_buscador_muestra_indice_y_atribucion(self):
        snap = _snap(parse_artificial_analysis([_models_page()]))
        snap["sources"]["arena"] = {"status": "ok", "models": [{"rank": 4, "model": "Model 0", "score": 1450}]}
        hits = search_models(snap, "model 0")
        card = render_model_card_html(hits[0])
        assert "en Artificial Analysis" in card and "índice 70.0 · 62 tok/s" in card
        assert "1450 elo" in card, "las demás fuentes siguen igual"
        assert AA_CREDIT in card

    def test_contexto_llm_y_enlace_de_fuente(self):
        from src.brain import _context_freshness_footer as _provenance_footer

        ctx = build_context(_snap(parse_artificial_analysis([_models_page()])))
        assert "[ARTIFICIAL ANALYSIS" in ctx and "índice 70.0 · 62 tok/s · $1.25 / $10.00 por 1M tok" in ctx
        assert "https://artificialanalysis.ai/" in _provenance_footer(ctx)

    def test_boton_del_menu_solo_con_clave(self, monkeypatch):
        from src.bot.keyboards import build_main_keyboard

        def callbacks():
            return [b.callback_data for row in build_main_keyboard().inline_keyboard for b in row]

        monkeypatch.setattr("src.config.ARTIFICIAL_ANALYSIS_API_KEY", None)
        assert "view:intelligence" not in callbacks()
        monkeypatch.setattr("src.config.ARTIFICIAL_ANALYSIS_API_KEY", "k")
        assert "view:intelligence" in callbacks()


class TestBriefings:
    async def test_semanal_incluye_top3_y_atribucion(self, tmp_path, monkeypatch):
        from src.bot import briefings, common
        from src.db import Database

        snap = _snap(parse_artificial_analysis([_models_page()]))

        async def load():
            return snap

        monkeypatch.setattr(common, "load_snapshot", load)
        monkeypatch.setattr(common, "db", Database(str(tmp_path / "w.db")))
        text = await briefings.build_weekly_digest_text()
        assert "Top 3 Inteligencia (Artificial Analysis)" in text
        assert AA_CREDIT in text

    async def test_hoy_conserva_atribucion_aunque_lo_redacte_el_llm(self, tmp_path, monkeypatch):
        from src.bot import briefings, common
        from src.db import Database

        snap = _snap(parse_artificial_analysis([_models_page()]))

        async def load():
            return snap

        class Brain:
            def draft_briefing(self, rankings, trending):
                assert "Top Inteligencia (Artificial Analysis)" in rankings
                return "Resumen pulido por el LLM sin enlaces."

        monkeypatch.setattr(common, "load_snapshot", load)
        monkeypatch.setattr(common, "db", Database(str(tmp_path / "h.db")))
        monkeypatch.setattr(common, "brain", Brain())
        text = await briefings.build_hoy_text()
        assert text.startswith("Resumen pulido") and AA_CREDIT in text


class TestUpdater:
    async def test_con_clave_se_guarda_y_la_reutilizada_conserva_su_fecha(self, tmp_path, monkeypatch):
        from tests.test_updater import OLD_V3, _make_updater, _models

        models = parse_artificial_analysis([_models_page()])
        fetched_at = "2026-12-02T09:00:00"

        async def fake_aa(previous=None, now=None):
            return {"status": "ok", "models": models, "fetched_at": fetched_at, "cached": True}

        monkeypatch.setattr("src.updater.fetch_artificial_analysis", fake_aa)
        updater, bot = _make_updater(tmp_path, monkeypatch, {"arena": {"status": "ok", "models": _models()}},
                                     old_snapshot=OLD_V3)
        await updater.check_and_update()
        with open(updater.output_path, encoding="utf-8") as f:
            saved = json.load(f)
        src = saved["sources"]["artificialanalysis"]
        assert src["status"] == "ok" and len(src["models"]) == 12
        assert src["last_successful_fetch_at"] == fetched_at
        assert bot.sent == [], "una fuente nueva no dispara alertas (no hay línea base)"

    async def test_sin_clave_no_aparece(self, tmp_path, monkeypatch):
        from tests.test_updater import OLD_V3, _make_updater, _models

        monkeypatch.setattr("src.config.ARTIFICIAL_ANALYSIS_API_KEY", None)
        updater, _ = _make_updater(tmp_path, monkeypatch, {"arena": {"status": "ok", "models": _models()}},
                                   old_snapshot=OLD_V3)
        await updater.check_and_update()
        with open(updater.output_path, encoding="utf-8") as f:
            assert "artificialanalysis" not in json.load(f)["sources"]


class TestRevisionCubic:
    """Fallos detectados en la revisión del PR #25."""

    async def test_excepcion_inesperada_de_aa_no_tumba_la_actualizacion(self, tmp_path, monkeypatch):
        from tests.test_updater import OLD_V3, _make_updater, _models

        async def boom(previous=None, now=None):
            raise RuntimeError("cambio de formato inesperado")

        monkeypatch.setattr("src.updater.fetch_artificial_analysis", boom)
        updater, _ = _make_updater(tmp_path, monkeypatch, {"arena": {"status": "ok", "models": _models()}},
                                   old_snapshot=OLD_V3)
        result = await updater.check_and_update()
        assert result["success"] is True
        with open(updater.output_path, encoding="utf-8") as f:
            saved = json.load(f)
        assert saved["sources"]["arena"]["status"] == "ok"
        assert saved["sources"]["artificialanalysis"]["status"] == "error"

    async def test_canary_sobrevive_a_excepcion_de_aa(self, monkeypatch):
        import src.canary as canary

        class Fetcher:
            async def fetch_all(self):
                return {}

        async def no_trending():
            return {}

        async def boom():
            raise RuntimeError("x")

        monkeypatch.setattr(canary, "DataFetcher", Fetcher)
        monkeypatch.setattr(canary, "fetch_trending", no_trending)
        monkeypatch.setattr(canary, "fetch_artificial_analysis", boom)
        report, _ = await canary.run()
        aa_line = next(line for line in report.splitlines() if line.startswith("| artificialanalysis"))
        assert "✅" in aa_line and "(opcional)" in aa_line

    def test_buscador_aa_no_pisa_precio_ni_gratis_de_openrouter(self):
        snap = _snap(parse_artificial_analysis([_page([_item(i, 70 - i, "Kimi K3" if i == 0 else None)
                                                         for i in range(12)])]))
        snap["sources"]["openrouter"] = {"status": "ok", "models": [
            {"rank": 2, "model": "Kimi K3", "prompt_per_m": 0.0, "completion_per_m": 0.0,
             "context_length": 262144, "is_free": True}]}
        hit = search_models(snap, "kimi")[0]
        assert hit["is_free"] is True and hit["context_length"] == 262144
        assert hit["prompt_per_m"] == 0.0

    def test_precio_parcial_no_se_muestra_como_cero(self):
        from src.insights import fmt_aa_metrics

        m = {"index": 70, "tokens_per_second": 50, "prompt_per_m": 1.0, "completion_per_m": None}
        assert "$" not in fmt_aa_metrics(m)
        snap = _snap([{**m, "rank": i + 1, "model": f"m{i}", "score": 70} for i in range(3)])
        assert "$0.00" not in build_context(snap)

    async def test_fallo_5xx_en_pagina_2_usa_la_1(self, monkeypatch):
        monkeypatch.setattr("src.config.ARTIFICIAL_ANALYSIS_API_KEY", "k")

        def handler(request):
            if request.url.params["page"] == "1":
                return httpx.Response(200, json=_page([_item(i, 70 - i) for i in range(12)], has_more=True))
            return httpx.Response(503, text="upstream down")

        _mock_http(monkeypatch, handler)
        res = await aa.fetch_artificial_analysis(now=NOW)
        assert res["status"] == "ok" and len(res["models"]) == 12

    def test_salto_grande_al_top10_o_al_podio_si_avisa(self):
        base = parse_artificial_analysis([_models_page(20)])

        def moved(frm, to):
            new = [dict(m) for m in base]
            for m in new:
                if m["rank"] == frm:
                    m["rank"] = to
                elif to <= m["rank"] < frm:
                    m["rank"] += 1
            return detect_changes(_snap(base), _snap(new))

        assert any(e["kind"] == "new" and "13 → 10" in e["text"] for e in moved(13, 10))
        assert any(e["kind"] == "podium" and "5 → 2" in e["text"] for e in moved(5, 2))
        jump_to_1 = moved(6, 1)
        assert [e["kind"] for e in jump_to_1].count("top1") == 1
        assert not any(e["kind"] == "podium" for e in jump_to_1), "sin duplicar el aviso del nº1"
        assert moved(18, 14) == [], "un movimiento en la cola no es noticia"

    def test_indices_imposibles_y_esquema_cambiado(self):
        weird = [_item(1, float("nan")), _item(2, 140), _item(3, float("inf")),
                 _item(4, 50, model_creator="Lab raro", pricing=None), _item(5, 40), _item(6, 30)]
        models = parse_artificial_analysis([_page(weird)])
        assert [m["model"] for m in models] == ["Model 4", "Model 5", "Model 6"]
        assert models[0]["creator"] is None and models[0]["prompt_per_m"] is None

    def test_solo_performance_v3(self):
        no_v3 = _item(1, 80)
        no_v3.pop("performance_v3")
        models = parse_artificial_analysis([_page([no_v3, _item(2, 70), _item(3, 60)])])
        assert models[0]["tokens_per_second"] is None, "no mezcla la mediana v1 con la media v3"

    def test_velocidad_negativa_se_descarta(self):
        bad = _item(1, 80, performance_v3={"mean_output_tokens_per_second": -5})
        models = parse_artificial_analysis([_page([bad, _item(2, 70), _item(3, 60)])])
        assert models[0]["tokens_per_second"] is None
