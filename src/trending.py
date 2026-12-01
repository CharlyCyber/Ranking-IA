"""Tendencias diarias de GitHub, Hacker News y Hugging Face con APIs oficiales (sin scraping).

- GitHub Search API: repos **de IA** creados en los últimos 7 días con más de
  1.000 estrellas (filtrados por palabras clave en nombre, descripción y topics).
- Algolia HN API (con fallback a Firebase oficial): historias recientes con más puntos.
- Hugging Face Trending API: modelos open-weights en tendencia.
"""

import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone

import httpx

from src.config import GITHUB_TOKEN
from src.html_utils import escape_html, safe_url
from src.parsers import ParseError, parse_github_search, parse_hf_trending, parse_hn_stories

logger = logging.getLogger(__name__)

GITHUB_SEARCH_URL = "https://api.github.com/search/repositories"
HN_SEARCH_URL = "https://hn.algolia.com/api/v1/search"
HN_FB_TOP_URL = "https://hacker-news.firebaseio.com/v0/topstories.json"
HN_FB_ITEM_URL = "https://hacker-news.firebaseio.com/v0/item/{}.json"
HF_TRENDING_URL = "https://huggingface.co/api/trending?type=model"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# GitHub: solo repos de IA y con popularidad extrema (>1k estrellas) para no saturar
# las notificaciones con repos pequeños (los de 200-300 estrellas hay cientos).
# No se exige ``topic:ai``: muchos repos de IA virales usan ``llm``, ``ai-agents``,
# ``transformer``… o ningún topic, y la combinación topic:ai + 24 h + >1k devolvía 0.
GITHUB_MIN_STARS = 1000
GITHUB_WINDOW_DAYS = 7
GITHUB_SEARCH_PAGE = 100
GITHUB_SEARCH_MAX_PAGES = 3

# Términos (tokens completos) que identifican un repo de IA en nombre, descripción o topics.
# Se evita "model"/"mcp" sueltos por ser demasiado genéricos.
# Fuertes: inequívocamente IA. Débiles: ambiguos si aparecen solos en la descripción
# (p. ej. "...con un servidor MCP para asistentes AI" no hace de un descargador un repo de IA).
AI_STRONG_KEYWORDS = (
    "llm", "llms", "gpt", "chatgpt", "claude", "gemini", "agentic", "machine-learning",
    "deep-learning", "openai", "anthropic", "llama",
    "qwen", "deepseek", "mistral", "ollama", "vllm", "langchain", "fine-tuning", "finetuning",
    "vlm", "multimodal", "genai", "generative-ai", "artificial-intelligence", "stable-diffusion",
    "text-to-image", "text-to-video", "prompt-engineering", "huggingface", "ai-agent",
    "ai-agents", "neural-network", "neural-networks",
)
AI_WEAK_KEYWORDS = (
    "ai", "agent", "agents", "ml", "neural", "rag", "inference", "embedding", "embeddings",
    "copilot", "codex", "speech-recognition", "tts", "asr", "prompt", "prompts", "chatbot",
    "pytorch",
    # Ambiguos fuera de IA: LoRa (radio), transformers de build en JS, difusión física.
    "lora", "transformer", "transformers", "diffusion",
)
AI_KEYWORDS = AI_STRONG_KEYWORDS + AI_WEAK_KEYWORDS
_AI_TOKENS = frozenset(AI_KEYWORDS)
_AI_STRONG = frozenset(AI_STRONG_KEYWORDS)
_TOKEN_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


def _tokens(text: str) -> set[str]:
    out: set[str] = set()
    for tok in _TOKEN_RE.findall(text.lower()):
        out.add(tok)
        out.update(tok.split("-"))
    return out


def is_ai_repo(repo: dict) -> bool:
    """True si el repo es de IA.

    - Cualquier término de IA en los **topics** o el **nombre** basta (señal deliberada del autor).
    - En la **descripción** hace falta un término fuerte (LLM, GPT, diffusion…) o al menos
      dos términos débiles distintos (p. ej. "AI" + "agent").
    """
    name = str(repo.get("full_name") or "").split("/")[-1]
    topic_tokens = _tokens(" ".join(str(t) for t in (repo.get("topics") or [])))
    if (topic_tokens | _tokens(name)) & _AI_TOKENS:
        return True
    desc_hits = _tokens(str(repo.get("description") or "")) & _AI_TOKENS
    return bool(desc_hits & _AI_STRONG) or len(desc_hits) >= 2


class TrendingError(Exception):
    """No se pudieron obtener las tendencias."""


async def fetch_github_trending(days: int = GITHUB_WINDOW_DAYS, per_query: int = 15) -> dict:
    """Repos de IA creados en los últimos ``days`` días con más de 1.000 estrellas.

    Busca todos los repos recientes con >1k estrellas (ordenados por estrellas) y se
    queda con los de IA por palabras clave. Una semana sin repos de IA grandes es un
    resultado válido (``items`` vacío), no un error: así la fuente no queda "stale".
    Se mantiene la clave ``general`` vacía por compatibilidad con las plantillas.
    """
    since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
    headers = {"Accept": "application/vnd.github+json", "User-Agent": UA}
    if GITHUB_TOKEN:
        headers["Authorization"] = f"Bearer {GITHUB_TOKEN}"

    repos: list[dict] = []
    async with httpx.AsyncClient(headers=headers, timeout=20, follow_redirects=True) as client:
        for page in range(1, GITHUB_SEARCH_MAX_PAGES + 1):
            try:
                resp = await client.get(
                    GITHUB_SEARCH_URL,
                    params={
                        "q": f"created:>{since} stars:>{GITHUB_MIN_STARS}",
                        "sort": "stars",
                        "order": "desc",
                        "per_page": GITHUB_SEARCH_PAGE,
                        "page": page,
                    },
                )
            except httpx.HTTPError as exc:
                if page > 1:
                    logger.warning("GitHub Search página %d falló (%s); se usan las anteriores.", page, exc)
                    break
                raise TrendingError(f"GitHub API no disponible: {exc}") from exc

            if resp.status_code != 200:
                if resp.status_code in (403, 429):
                    logger.warning("GitHub Search rate limit (%s).", resp.status_code)
                if page > 1:
                    break
                raise TrendingError(f"GitHub Search: status={resp.status_code}")

            try:
                payload = resp.json()
            except ValueError as exc:
                raise TrendingError(f"GitHub Search devolvió JSON inválido: {exc}") from exc
            if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
                raise TrendingError("GitHub Search: respuesta sin items")

            items = payload["items"]
            if not items:
                break  # resultado vacío explícito: válido (semana sin repos >1k★)
            try:
                repos.extend(parse_github_search(payload))
            except ParseError as exc:
                # Respuesta no vacía pero irreconocible: cambio de esquema → error, no "0 repos".
                raise TrendingError(f"GitHub Search falló: {exc}") from exc

            ai_so_far = sum(1 for r in repos if r["stars"] > GITHUB_MIN_STARS and is_ai_repo(r))
            if len(items) < GITHUB_SEARCH_PAGE or ai_so_far >= per_query:
                break

    ai_repos = [r for r in repos if r["stars"] > GITHUB_MIN_STARS and is_ai_repo(r)][:per_query]

    return {
        "status": "ok",
        "since": since,
        "window_days": days,
        "ai": ai_repos[:10],
        "general": [],
        "items": ai_repos,
    }


async def fetch_hackernews(top_n: int = 8, min_points: int = 80) -> dict:
    """Historias de HN de las últimas 24 h ordenadas por puntos."""
    try:
        return await _fetch_hn_algolia(top_n, min_points)
    except TrendingError as exc:
        logger.warning("Algolia HN no disponible (%s); usando API oficial de HN.", exc)
        return await _fetch_hn_firebase(top_n, min_points)


async def _fetch_hn_algolia(top_n: int, min_points: int) -> dict:
    params = {
        "tags": "story",
        "numericFilters": f"points>{min_points}",
        "hitsPerPage": top_n * 2,
    }
    try:
        async with httpx.AsyncClient(headers={"User-Agent": UA}, timeout=15) as client:
            resp = await client.get(HN_SEARCH_URL, params=params)
            resp.raise_for_status()
            payload = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise TrendingError(f"HN API no disponible: {exc}") from exc

    try:
        stories = parse_hn_stories(payload)
    except ParseError as exc:
        raise TrendingError(str(exc)) from exc

    return {"status": "ok", "items": stories[:top_n]}


async def _fetch_hn_firebase(top_n: int, min_points: int) -> dict:
    """Fallback: API oficial HN (Firebase). Trae topstories + detalle de items."""
    try:
        async with httpx.AsyncClient(headers={"User-Agent": UA}, timeout=15) as client:
            top = await client.get(HN_FB_TOP_URL)
            top.raise_for_status()
            ids = top.json()[: max(top_n * 3, 30)]

            stories = []
            for item_id in ids[: top_n * 2]:
                if len(stories) >= top_n:
                    break
                resp = await client.get(HN_FB_ITEM_URL.format(item_id))
                if resp.status_code != 200:
                    continue
                item = resp.json() or {}
                if item.get("type") != "story" or not item.get("title"):
                    continue
                points = int(item.get("score") or 0)
                if points < min_points:
                    continue
                stories.append(
                    {
                        "title": str(item["title"]),
                        "points": points,
                        "comments": int(item.get("descendants") or 0),
                        "url": str(item.get("url") or f"https://news.ycombinator.com/item?id={item_id}"),
                    },
                )
    except (httpx.HTTPError, ValueError) as exc:
        raise TrendingError(f"HN Firebase API no disponible: {exc}") from exc

    if not stories:
        raise TrendingError("HN Firebase API devolvió 0 historias")
    return {"status": "ok", "items": stories[:top_n], "source": "firebase"}


async def fetch_huggingface_trending(top_n: int = 10) -> dict:
    """Modelos open-weights en tendencia desde la API pública de Hugging Face."""
    try:
        async with httpx.AsyncClient(headers={"User-Agent": UA}, timeout=15, follow_redirects=True) as client:
            resp = await client.get(HF_TRENDING_URL)
            resp.raise_for_status()
            models = parse_hf_trending(resp.json())
            return {"status": "ok", "items": models[:top_n]}
    except (httpx.HTTPError, ValueError, ParseError) as exc:
        raise TrendingError(f"Hugging Face API no disponible: {exc}") from exc


async def fetch_trending() -> dict[str, dict]:
    """GitHub + HN + Hugging Face en paralelo. Cada fuente falla de forma independiente."""
    gh_task = asyncio.create_task(fetch_github_trending())
    hn_task = asyncio.create_task(fetch_hackernews())
    hf_task = asyncio.create_task(fetch_huggingface_trending())
    gh_res, hn_res, hf_res = await asyncio.gather(gh_task, hn_task, hf_task, return_exceptions=True)

    results: dict[str, dict] = {}
    if isinstance(gh_res, Exception):
        logger.error("Trending GitHub: %s", gh_res)
        results["github"] = {"status": "error", "error": str(gh_res)[:300]}
    else:
        results["github"] = gh_res

    if isinstance(hn_res, Exception):
        logger.error("Trending HN: %s", hn_res)
        results["hackernews"] = {"status": "error", "error": str(hn_res)[:300]}
    else:
        results["hackernews"] = hn_res

    # Hugging Face es fuente complementaria: si está disponible se incluye; si no, no ensucia stale
    if not isinstance(hf_res, Exception):
        results["huggingface"] = hf_res
    else:
        logger.info("Trending Hugging Face omitido: %s", hf_res)

    return results


def render_trending_brief(github: dict, hackernews: dict, huggingface: dict | None = None) -> str:
    """Plantilla HTML segura (con escapado estricto) del bloque de tendencias para /hoy."""
    parts: list[str] = []

    if github.get("status") == "ok":
        lines = []
        for r in (github.get("ai") or [])[:5]:
            raw_name = str(r.get("full_name") or "")
            name = escape_html(raw_name)
            url = safe_url(r.get("url") or f"https://github.com/{raw_name}")
            stars = int(r.get("stars") or 0)
            title_html = f'<a href="{url}"><b>{name}</b></a>' if url else f"<b>{name}</b>"
            line = f"⭐ {title_html} ({stars:,}★)"
            desc = (r.get("description") or "").strip()
            if desc:
                line += "\n   " + escape_html(desc[:120])
            lines.append(line)
        if lines:
            parts.append("🐙 <b>Tendencias en GitHub (IA · +1K★)</b>\n" + "\n".join(lines))

    if huggingface and huggingface.get("status") == "ok":
        hf_lines = []
        for m in (huggingface.get("items") or [])[:4]:
            repo_id = escape_html(m.get("id") or "")
            url = safe_url(m.get("url"))
            likes = int(m.get("likes") or 0)
            tag = escape_html(m.get("pipeline_tag") or "model")
            label = f'<a href="{url}">{repo_id}</a>' if url else repo_id
            hf_lines.append(f"• {label} ({likes:,}❤️ · {tag})")
        if hf_lines:
            parts.append("🤗 <b>Hugging Face (Open-Weights)</b>\n" + "\n".join(hf_lines))

    if hackernews.get("status") == "ok":
        lines = []
        for s in (hackernews.get("items") or [])[:5]:
            title = escape_html(s.get("title") or "")
            url = safe_url(s.get("url"))
            points = int(s.get("points") or 0)
            comments = int(s.get("comments") or 0)
            link = f'<a href="{url}">{title}</a>' if url else title
            lines.append(f"• {link} ({points} pts, {comments} 💬)")
        if lines:
            parts.append("🔥 <b>Hacker News</b>\n" + "\n".join(lines))

    if not parts:
        return "<i>Las tendencias no están disponibles ahora mismo.</i>"
    return "\n\n".join(parts)
