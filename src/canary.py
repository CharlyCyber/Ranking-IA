"""Canary semanal: ejecuta cada fuente contra la web/API REAL y valida el resultado.

Los tests unitarios usan capturas guardadas (fixtures), así que siguen en verde
aunque una web cambie su formato. Este script detecta ese caso: si un parser
devuelve 0 filas o la fuente falla, sale con código 1 y deja un informe Markdown.

No envía mensajes de Telegram ni escribe en la base de datos.

Uso: ``python -m src.canary [--report ruta.md]``
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import datetime, timezone

from src.artificial_analysis import fetch_artificial_analysis
from src.fetcher import DataFetcher
from src.trending import fetch_trending
from src.validator import validate_source

# Fuentes cuya ausencia no es un fallo (complementarias).
OPTIONAL_SOURCES = {"huggingface", "artificialanalysis"}
EXPECTED_SOURCES = ("arena", "openrouter", "github", "hackernews", "huggingface", "artificialanalysis")


def _count(payload: dict) -> int:
    for key in ("models", "items"):
        if isinstance(payload.get(key), list):
            return len(payload[key])
    return 0


def evaluate(results: dict[str, dict]) -> tuple[list[dict], bool]:
    """Devuelve (filas del informe, ok_global)."""
    rows: list[dict] = []
    ok_global = True
    for name in EXPECTED_SOURCES:
        payload = results.get(name)
        if not isinstance(payload, dict):
            optional = name in OPTIONAL_SOURCES
            rows.append({"source": name, "ok": optional, "count": 0, "method": "-",
                         "detail": "omitida (opcional)" if optional else "sin respuesta"})
            ok_global = ok_global and optional
            continue
        errors = validate_source(name, payload)
        ok = not errors
        if errors and name in OPTIONAL_SOURCES:
            # Complementaria: se informa del problema pero no abre un issue.
            ok = True
            errors = [f"(opcional) {e}" for e in errors]
        ok_global = ok_global and ok
        rows.append(
            {
                "source": name,
                "ok": ok,
                "count": _count(payload),
                "method": str(payload.get("method") or "-"),
                "detail": "; ".join(errors)[:200] if errors else "",
            }
        )
    return rows, ok_global


def render_report(rows: list[dict], ok_global: bool) -> str:
    when = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    head = "✅ Todas las fuentes responden" if ok_global else "❌ Hay fuentes caídas o con formato cambiado"
    lines = [
        f"### {head}",
        "",
        f"_Canary ejecutado el {when} contra las webs/APIs reales._",
        "",
        "| Fuente | Estado | Filas | Método | Detalle |",
        "|---|---|---|---|---|",
    ]
    for r in rows:
        status = "✅" if r["ok"] else "❌"
        detail = " ".join((r["detail"] or "").split()).replace("|", "\\|")
        lines.append(f"| {r['source']} | {status} | {r['count']} | {r['method']} | {detail} |")
    if not ok_global:
        lines += [
            "",
            "Si el detalle dice `0 filas parseadas`, la web cambió de formato y hay que "
            "actualizar el parser en `src/parsers.py` (y la captura en `tests/fixtures/`).",
        ]
    return "\n".join(lines) + "\n"


async def run() -> tuple[str, bool]:
    results = await DataFetcher().fetch_all()
    results.update(await fetch_trending())
    try:
        aa = await fetch_artificial_analysis()  # None si no hay clave: se informa como omitida
    except Exception as exc:  # noqa: BLE001 — opcional: no aborta el informe
        aa = {"status": "error", "error": f"Artificial Analysis: {exc}"[:300]}
    if aa is not None:
        results["artificialanalysis"] = aa
    rows, ok_global = evaluate(results)
    return render_report(rows, ok_global), ok_global


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--report", help="Ruta donde guardar el informe Markdown")
    args = parser.parse_args(argv)
    report, ok_global = asyncio.run(run())
    print(report)
    if args.report:
        with open(args.report, "w", encoding="utf-8") as f:
            f.write(report)
    return 0 if ok_global else 1


if __name__ == "__main__":
    sys.exit(main())
