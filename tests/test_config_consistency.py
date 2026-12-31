"""Recomendación 4: una sola fuente de verdad para la configuración.

Estos tests fallan si vuelve a aparecer configuración duplicada:
- versión distinta entre pyproject.toml y src/config.py (o fija en el código),
- variables de entorno leídas fuera de src/config.py,
- URLs de fuentes copiadas fuera de config.URLS,
- defaults de la app repetidos en render.yaml / Dockerfile,
- .env.example documentando un default distinto del real.
"""

import ast
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from src import config

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
PY_FILES = sorted(p for p in SRC.rglob("*.py") if "__pycache__" not in p.parts)


def _src_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_app_version_matches_pyproject():
    # Regex en vez de tomllib: el proyecto soporta Python 3.10.
    match = re.search(r'^version\s*=\s*"([^"]+)"', (ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.M)
    assert match, "pyproject.toml sin version"
    assert config.APP_VERSION == match.group(1)


def test_no_hardcoded_version_strings_in_src():
    pattern = re.compile(r"""["']\d+\.\d+\.\d+["']""")
    offenders = [
        f"{p.relative_to(ROOT)}:{n}"
        for p in PY_FILES
        if p.name != "config.py"
        for n, line in enumerate(_src_text(p).splitlines(), 1)
        if pattern.search(line) and "version" in line.lower()
    ]
    assert offenders == [], f"Usa config.APP_VERSION en vez de una versión fija: {offenders}"


_ENV_NAMES = {"getenv", "environ", "getenvb", "environb", "putenv"}


def _env_access(tree: ast.AST) -> list[int]:
    """Líneas que leen el entorno: os.getenv/os.environ (con alias) o ``from os import getenv``."""
    os_aliases = {"os"}
    hits = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            os_aliases |= {a.asname or a.name for a in node.names if a.name == "os"}
            if any(a.name.startswith("dotenv") for a in node.names):
                hits.append(node.lineno)
        elif isinstance(node, ast.ImportFrom):
            if node.module == "os" and any(a.name in _ENV_NAMES for a in node.names):
                hits.append(node.lineno)
            if (node.module or "").startswith("dotenv"):
                hits.append(node.lineno)
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and node.attr in _ENV_NAMES
            and isinstance(node.value, ast.Name)
            and node.value.id in os_aliases
        ):
            hits.append(node.lineno)
    return sorted(set(hits))


def test_env_access_detector_catches_aliases():
    for code in (
        "import os\nos.getenv('X')",
        "import os as o\no.environ['X']",
        "from os import getenv\ngetenv('X')",
        "from os import environ as e",
        "from dotenv import dotenv_values",
    ):
        assert _env_access(ast.parse(code)), code
    assert not _env_access(ast.parse("import os\nos.path.join('a')"))


def test_env_vars_only_read_in_config():
    offenders = [
        f"{p.relative_to(ROOT)}:{line}"
        for p in PY_FILES
        if p.name != "config.py"
        for line in _env_access(ast.parse(_src_text(p)))
    ]
    assert offenders == [], f"Lee la variable en src/config.py e impórtala: {offenders}"


def test_source_urls_live_only_in_config():
    offenders = []
    for key, url in config.URLS.items():
        literal = re.compile(r"""["']""" + re.escape(url) + r"""["']""")
        for p in PY_FILES:
            if p.name != "config.py" and literal.search(_src_text(p)):
                offenders.append(f"{key} → {p.relative_to(ROOT)}")
    assert offenders == [], f"Usa config.URLS[...] en vez de copiar la URL: {offenders}"


def test_every_citable_source_has_label_and_url():
    for key in ("arena", "openrouter", "artificialanalysis", "github", "huggingface", "hackernews"):
        assert config.URLS[key].startswith("https://")
        assert config.SOURCE_LABELS[key]


def test_label_consumers_reuse_config():
    from src import artificial_analysis, detector, insights, send_guard

    assert send_guard.SOURCE_LABELS is config.SOURCE_LABELS
    assert artificial_analysis.LABEL == config.SOURCE_LABELS["artificialanalysis"]
    assert artificial_analysis.ATTRIBUTION_URL == config.URLS["artificialanalysis"]
    assert detector.SOURCE_DISPLAY["artificialanalysis"] == config.SOURCE_LABELS["artificialanalysis"]
    assert config.URLS["artificialanalysis"] in insights.AA_CREDIT


def test_render_yaml_only_declares_secrets():
    # Sin PyYAML (no está en requirements): cada "- key:" debe ir seguido de "sync: false".
    lines = [ln.strip() for ln in (ROOT / "render.yaml").read_text(encoding="utf-8").splitlines()]
    keys = [(i, ln.split(":", 1)[1].strip()) for i, ln in enumerate(lines) if ln.startswith("- key:")]
    assert keys, "render.yaml sin envVars"
    hardcoded = [key for i, key in keys if i + 1 >= len(lines) or lines[i + 1] != "sync: false"]
    assert hardcoded == [], f"render.yaml repite defaults de src/config.py: {hardcoded}"
    # Solo secretos o datos propios de cada despliegue (sin default en config).
    allowed = {
        "TELEGRAM_TOKEN",
        "GEMINI_API_KEY",
        "GROQ_API_KEY",
        "OPENROUTER_API_KEY",
        "TAVILY_API_KEY",
        "ARTIFICIAL_ANALYSIS_API_KEY",
        "GITHUB_TOKEN",
        "TURSO_DATABASE_URL",
        "TURSO_AUTH_TOKEN",
        "CHAT_ID",
        "ADMIN_USER_ID",
        "PUBLIC_URL",
        "PUBLIC_CHANNEL_ID",
        "WEBHOOK_SECRET",
    }
    extra = sorted({key for _, key in keys} - allowed)
    assert extra == [], f"render.yaml declara variables que no son secretos: {extra}"


def test_dockerfile_env_only_has_image_settings():
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    # Todas las instrucciones ENV (con continuaciones de línea), no solo la primera.
    blocks = re.findall(r"^\s*ENV\s+((?:.*\\\n)*.*)$", text, re.M | re.I)
    assert blocks, "No se encontró ningún ENV en el Dockerfile"
    keys = set()
    for block in blocks:
        keys |= set(re.findall(r"([A-Za-z_][A-Za-z0-9_]*)=", block))
        legacy = re.match(r"\s*([A-Za-z_][A-Za-z0-9_]*)\s+[^=\s]", block)  # sintaxis "ENV KEY valor"
        if legacy and "=" not in block.split()[0]:
            keys.add(legacy.group(1))
    image_only = {
        "PYTHONDONTWRITEBYTECODE",
        "PYTHONUNBUFFERED",
        "PIP_NO_CACHE_DIR",
        "PLAYWRIGHT_BROWSERS_PATH",
        "SKIP_CHROMIUM_INSTALL",
        "PORT",
    }
    assert keys <= image_only, f"El Dockerfile repite defaults de src/config.py: {sorted(keys - image_only)}"


def _env_example_defaults() -> dict[str, str]:
    defaults = {}
    for line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if value.strip():
            defaults[key.strip()] = value.strip()
    return defaults


def test_env_example_matches_config_defaults():
    """Importa config sin ninguna de esas variables y compara con lo documentado."""
    documented = _env_example_defaults()
    assert documented, ".env.example no documenta ningún default"
    env = {k: v for k, v in os.environ.items() if k not in documented}
    script = (
        "import json, sys\n"
        "from src import config\n"
        "out = {}\n"
        "for key in json.loads(sys.argv[1]):\n"
        "    val = getattr(config, key, None)\n"
        "    if isinstance(val, (list, tuple)):\n"
        "        val = ','.join(map(str, val))\n"
        "    elif isinstance(val, bool):\n"
        "        val = str(val).lower()\n"
        "    out[key] = None if val is None else str(val)\n"
        "print(json.dumps(out))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script, json.dumps(sorted(documented))],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    real = json.loads(result.stdout.strip().splitlines()[-1])
    mismatches = {k: (v, real[k]) for k, v in documented.items() if real[k] != v}
    assert mismatches == {}, f".env.example (documentado, real): {mismatches}"
