<div align="center">
  <img src="assets/readme-banner.svg" alt="" width="100%" />
  <h1>🏆 Ranking AI Agent v4 — Free AI Leaderboard Hub | Source Available</h1>
  <p>
  <a href="https://github.com/CharlyCyber/Ranking-IA/actions/workflows/ci.yml"><img alt="CI" src="https://img.shields.io/github/actions/workflow/status/CharlyCyber/Ranking-IA/ci.yml?branch=main&amp;style=flat-square&amp;label=CI&amp;color=a8f01c&amp;labelColor=171c13" /></a>
  <img alt="Top language" src="https://img.shields.io/github/languages/top/CharlyCyber/Ranking-IA?style=flat-square&amp;color=a8f01c&amp;labelColor=171c13" />
  <img alt="Stars" src="https://img.shields.io/github/stars/CharlyCyber/Ranking-IA?style=flat-square&amp;color=a8f01c&amp;labelColor=171c13" />
  <img alt="Last commit" src="https://img.shields.io/github/last-commit/CharlyCyber/Ranking-IA?style=flat-square&amp;color=a8f01c&amp;labelColor=171c13" />
  </p>
</div>


Plataforma pública y gratuita (Bot de Telegram + Dashboard Web / Mini App + API Abierta + RSS) con **revisiones horarias programadas por GitHub Actions** de rankings, precios y tendencias de modelos de IA; la frescura real depende de cuándo publiquen las fuentes upstream. Incluye **reporte diario** (`/hoy`), **menús instantáneos a 0 tokens** y **Modo Inline** para compartir comparativas en cualquier grupo. Render Free atiende Telegram por **webhook**, sin mantener el servicio despierto con pings.

> 🟢 **¿Quieres desplegarlo con planes gratuitos?** Consulta [**DEPLOY_24_7_GRATIS.md**](DEPLOY_24_7_GRATIS.md). Los límites, suspensión e inclusiones de cada hosting/proveedor pueden cambiar: ningún plan gratuito garantiza uptime ni coste cero permanente.

## ✨ Novedades (v4.7)

- **Scraping y APIs resilientes (2026+)**:
  - **LMSYS / Arena**: soporte dual de tablas clásicas y tarjetas modernas (12 categorías: `Text`, `Agent`, `WebDev`, `Vision`, `Document`, `Search`, imagen y vídeo).
  - **OpenRouter**: uso semanal de tokens (con soporte de crecimientos `>999%` y negativos) + cruce automático con la **API pública gratuita `/api/v1/models`** para precios `$/1M tokens`, contexto y modelos `:free`.
  - **Artificial Analysis** (opcional, con `ARTIFICIAL_ANALYSIS_API_KEY`): Intelligence Index 0-100, velocidad (tok/s) y precio por modelo vía su API gratuita. Se refresca cada `AA_REFRESH_HOURS` (6 h) para no agotar la cuota de 100 peticiones/día; solo alerta de nuevo nº1, entradas al Top 10 y podio. Datos atribuidos a [artificialanalysis.ai](https://artificialanalysis.ai/) en cada vista.
  - **GitHub Search API**, **Hugging Face Trending (Open-Weights)** y **Hacker News** (Algolia + fallback Firebase).
- **Ingeniería de IA segura y sin coste descontrolado**:
  - **Menús interactivos y buscador a 0 tokens** (`/menu`, `/buscar`, `/chart`): las consultas habituales responden en `<50 ms` sin gastar llamadas al LLM.
  - **Caché global de `/hoy`**: el briefing diario se redacta **1 sola vez por snapshot** y se sirve desde caché a miles de usuarios.
  - **Gemini en el despliegue Actions + Render**: el cron y el reporte usan `GEMINI_API_KEY`; el chat local conserva opcionalmente la cascada **Gemini → Groq → OpenRouter `openrouter/free`**.
  - **Defensa Anti-Prompt-Injection & Sanitizador HTML**: separación estricta de `system_instruction`, aislamiento `<untrusted_data>` para textos de GitHub/HN y whitelist HTML con cierre automático de etiquetas.
- **Base técnica para uso público; escala según los límites de hosting y proveedores**:
  - **Persistencia compartida con Turso/libSQL** vía HTTP API sin dependencias extra; es obligatoria en la topología Actions + webhook para snapshots, suscriptores, historial y límites.
  - **Difusión en Canal Público** (`PUBLIC_CHANNEL_ID`): una sola publicación llega a todos los lectores del canal; los chats con preferencias individuales se envían por separado y están sujetos a límites de Telegram.
  - **Preferencias por usuario** (`/alertas`): elige recibir *Todas*, *Solo Nuevo #1*, *Solo Coding/UI* o *Silenciar*.
  - **Dashboard simplificado para principiantes**: interfaz ligera enfocada solo en lo esencial (la mejor IA hoy, tareas rápidas y explicación en palabras simples), con fondo animado de **shaders WebGL**, gradientes y un toque **3D** en las tarjetas.
  - **Alertas de repos de IA de alta curva (digest diario)**: las notificaciones de GitHub solo anuncian repos **de IA** creados en los **últimos 7 días** con **más de 1.000 estrellas** (detectados por nombre, topics y descripción, sin depender de la etiqueta `topic:ai`) y **crecimiento extremo** (+500★), para evitar el ruido de los cientos de repos pequeños; cada aviso incluye una breve explicación de qué es y para qué sirve el repo. Por defecto se envía **máximo 1 aviso al día** (`ALERT_COOLDOWN_HOURS=24`); solo los repos recién descubiertos con ≥10.000★ o los conocidos con +2.000★ en 24 h pueden saltarse el cooldown, sin repetir el mismo repo en 24 h.
  - **Modo Inline viral (`@TuBot modelo`)**: comparte fichas de cualquier modelo en cualquier chat o grupo a coste cero.
  - **Notas de voz y audios**: envía una nota de voz o un archivo de audio; se transcribe con Groq Whisper (o Gemini como respaldo) y se responde con el mismo pipeline del chat libre. Requiere `GROQ_API_KEY` o `GEMINI_API_KEY` (en despliegues existentes ya suelen estar configuradas).
  - **Respaldo determinista sin IA**: si todos los proveedores están ocupados o se agota la cuota diaria, el bot responde con los datos directos del snapshot (0 tokens) — enrutado por intención a General/Coding/Multimodal/Gratis/OpenRouter — en lugar del mensaje de error. Además, cada proveedor reintenta 1 vez con pausa de 2 s ante fallos transitorios antes de pasar al siguiente.
  - **Open Data Hub**: Dashboard adaptable como **Telegram Mini App**, feed **RSS 2.0** (`/feed.xml`), **gráficas SVG dinámicas** (`/api/chart.svg`) y **badges Shields.io** (`/api/badge/arena`).

## 🏗️ Arquitectura

```text
src/
├── main.py        # Punto de entrada: arranca Flask + bot y registra los handlers
├── bot/           # Bot de Telegram, un módulo por responsabilidad:
│   ├── common.py      # Estado compartido (db, brain, updater) + envío de mensajes y carga del snapshot
│   ├── keyboards.py   # Teclados inline (menú y preferencias)
│   ├── commands.py    # /start, /menu, /alertas, /seguir, /dejar, /buscar, /chart…
│   ├── admin.py       # /status, /testalerta, /forceupdate (auth admin)
│   ├── briefings.py   # /hoy cacheado, /semanal y envío programado (con fusible)
│   ├── callbacks.py   # Botones inline (0 tokens)
│   ├── inline.py      # Modo Inline (@bot <modelo>)
│   ├── chat.py        # Chat libre, notas de voz/audio, /olvidar
│   └── jobs.py        # Error handler, jobs programados y post_init
├── send_guard.py  # Fusible global de envíos + aviso de fuentes caídas
├── canary.py      # Prueba semanal de las fuentes contra las webs reales
├── artificial_analysis.py # Fuente opcional Artificial Analysis (índice, velocidad, precio) con caché de cuota
├── transcriber.py # Notas de voz / audios → texto (Groq Whisper, con respaldo Gemini)
├── brain.py       # Multi-proveedor configurable + respuestas fundamentadas, citas y guardrails
├── live_search.py # Búsqueda web opcional bajo demanda (Tavily) con URLs/citas validadas
├── insights.py    # Analítica determinista: Calidad/Precio, modelos gratis, buscador y gráficas SVG/QuickChart
├── html_utils.py  # Sanitizador HTML estricto para Telegram y partición segura de mensajes largos
├── fetcher.py     # Captura: OpenRouter Catalog API + Playwright con navegador único y espera de hidratación
├── parsers.py     # Parsers deterministas (Arena clásico/2026, OpenRouter, GitHub, HF, HN)
├── validator.py   # Safety net por fuente antes de persistir
├── detector.py    # Diff local determinista + delta histórico de estrellas + filtro por preferencias
├── trending.py    # APIs oficiales de GitHub, Hugging Face y Hacker News (sin scraping)
├── updater.py     # Orquestador con asyncio.Lock, difusión a canal público y limpieza de bots bloqueados
├── db.py          # SQLite local + Turso Cloud compartido (HTTP Pipeline)
├── daily_report.py # Reporte diario idempotente desde GitHub Actions
├── webhook.py     # Validación y enqueue de updates de Telegram
├── web.py         # Dashboard Web / Telegram Mini App + API REST + RSS + Badges
└── keepalive.py   # Servidor Flask + healthcheck + endpoint del webhook
```

## 🕒 Frescura, conversación y despliegue escalable

- `.github/workflows/daily_scrape.yml` pide una revisión horaria y ejecuta el reporte diario a la hora UTC configurada (`DAILY_BRIEF_HOUR=9` por defecto). GitHub puede retrasar sus cron bajo carga y las fuentes upstream no cambian necesariamente cada hora. Cada respuesta conversacional incluye hora del snapshot, fuentes disponibles y aviso si el snapshot supera 5 minutos o contiene fuentes stale.
- **Digest diario anti-spam**: en el despliegue Actions + Render, las revisiones horarias guardan cambios sin broadcasts intermedios y `src.daily_report` entrega un único briefing diario. En modo local/polling se conservan `ALERT_COOLDOWN_HOURS` (24 h por defecto) y las excepciones virales configuradas. Los cambios aparecen en `/hoy` y en el briefing; la marca de notificados se guarda en `app_state` (Turso en producción).
- **Fusible de envíos** (best-effort): como máximo `MAX_BROADCASTS_PER_DAY` (5) envíos automáticos —alertas, briefing diario y resumen semanal— en 24 h, aunque falle la lógica de alertas. Cada envío cuenta 1 aunque llegue a varios suscriptores; los intentos que no llegan a nadie no consumen cupo. Si se alcanza, el bot deja de enviar y avisa una sola vez al admin: un bug futuro cuesta 5 mensajes, no 60. Límites: la reserva es atómica dentro del proceso del bot (no entre procesos distintos) y, si la base de datos falla, se permite el envío para no dejar el bot mudo.
- **Fuentes caídas a la vista**: el briefing diario y el resumen semanal señalan las fuentes que llevan `STALE_ALERT_DAYS` (3) días o más sin datos nuevos.
- **Canary semanal** (`.github/workflows/source_canary.yml`): cada lunes ejecuta las fuentes contra las webs reales (`python -m src.canary`) con las mismas reglas de validación que el bot (p. ej. mínimo de modelos por ranking). Abre un issue si alguna fuente obligatoria falla o si el propio canary no puede ejecutarse, y lo cierra cuando todo vuelve a funcionar. Excepciones: una semana sin repos de IA en GitHub es válida, y Hugging Face es complementaria (se informa, pero no abre issue). Los tests unitarios usan capturas guardadas y no detectan cambios de formato de las webs.
- **Dependabot** (`.github/dependabot.yml`): un PR semanal agrupado con las actualizaciones minor/patch de Python (las major llegan por separado) y uno mensual agrupado de GitHub Actions. Playwright se excluye: su versión debe coincidir con la imagen base del `Dockerfile` y se actualiza a mano.
- **Configuración en un solo sitio**: `src/config.py` es la única fuente de verdad de variables de entorno, valores por defecto, versión (`APP_VERSION`, igual que `pyproject.toml`), URLs y nombres de las fuentes. `render.yaml` solo declara secretos y el `Dockerfile` solo lo propio de la imagen (`SKIP_CHROMIUM_INSTALL`, `PORT`). `tests/test_config_consistency.py` falla si vuelve a aparecer una copia, o si `.env.example` documenta un default distinto del real.
- Con `TAVILY_API_KEY`, las preguntas abiertas consultan la web bajo demanda, aportan hasta tres textos extraídos de página cuando el proveedor los devuelve (si no, fragmentos) como evidencia no confiable y enlazan solo citas `[S1]`…`[S5]` que devuelve el buscador; una consulta idéntica se cachea cinco minutos. Configura `LIVE_SEARCH_DAILY_LIMIT`; sin clave, con cuota agotada o si falla el proveedor, el bot lo indica y limita la respuesta a los datos disponibles. La pregunta se envía al proveedor de búsqueda y al proveedor LLM configurado: no envíes información sensible. Ver resultados no equivale a verificar la fuente primaria.
- El chat conserva hasta 20 mensajes por conversación y los limpia tras 7 días. `/olvidar` borra el historial del chat. Las respuestas se fundamentan en el snapshot disponible; si un dato no está ahí, el bot debe indicarlo en vez de inventarlo.
- En la topología gratuita usa una sola instancia de bot en Render con `PUBLIC_URL` (o `RENDER_EXTERNAL_URL`) para webhook. GitHub Actions es el único scheduler de scraping y reporte; no ejecutes otro worker con el mismo token. Turso es obligatorio para compartir snapshots, historial, suscriptores y límites entre Actions y Render.
- `APP_MODE=all` combina web y bot; `APP_MODE=bot` permite un worker webhook y `APP_MODE=web` sirve solo el dashboard/API. Sin `PUBLIC_URL`, el bot local conserva long polling. Para varias réplicas web, configura Turso y límites globales en CDN/API gateway.
- El workflow de Actions y el modo webhook usan solo `GEMINI_API_KEY` para generar texto; no activan Groq/OpenRouter como fallbacks LLM. En desarrollo local el chat puede configurar la cascada con `GEMINI_MODELS`, `GROQ_MODELS` y `OPENROUTER_FREE_MODELS`. La cuota, disponibilidad, modelos y condiciones dependen de cada proveedor.

### Si recibes «🧯 Fusible de envíos activado»

El bot ha agotado el cupo compartido de alertas, briefing diario y resumen semanal; **no ha dejado de recopilar datos**. `/hoy` sigue disponible. La ventana es móvil, no un día de calendario: los huecos se recuperan automáticamente cuando los envíos cumplen 24 h. El aviso al admin también se limita a uno cada 24 h. No hace falta reiniciar ni borrar el estado.

Antes de subir `MAX_BROADCASTS_PER_DAY`:

1. En Render → servicio → **Logs**, busca `Repo viral detectado`, `📣` y `Fusible de envíos` durante las últimas 24 h. Comprueba también el workflow **Hourly Rankings & Daily Report** si asumió los envíos.
2. Revisa que `ALERT_COOLDOWN_HOURS` no esté a `0` y que solo haya una instancia del bot. Cinco envíos pueden ser legítimos con varios repos virales distintos, pero no deberían ser repeticiones horarias del mismo repo.
3. Si inspeccionas la BD, `app_state.send_guard_log` contiene las reservas recientes (`at`, `kind`: `alert`, `briefing`, `weekly`), `last_broadcast_at` el cooldown general y `repo_alerts_sent_at` el cooldown por repo. No publiques tokens ni credenciales al compartir registros.

El tamaño total de un repo conocido no basta para declarar cada incremento como viral. Además, el delta móvil de 24 h puede seguir por encima del umbral en revisiones sucesivas: por eso se deduplica por identidad del repo, no solo por el texto cambiante del resumen. El fusible global se mantiene como última protección.

## 🚀 Setup local rápido

```bash
# 1. Dependencias
pip install -r requirements-dev.txt
python -m playwright install --with-deps chromium

# 2. Configuración
cp .env.example .env   # rellena TELEGRAM_TOKEN, GEMINI_API_KEY, CHAT_ID, ADMIN_USER_ID; deja PUBLIC_URL vacío para polling local

# 3. Lint y tests
ruff check .
pytest -q

# 4. Arrancar bot + dashboard web (http://localhost:5000/dashboard)
python -m src.main
```

## 🤖 Comandos del Bot

| Comando | Coste LLM | Descripción |
|---------|:---------:|-------------|
| `/start` / `/menu` | **0 tokens** | Panel interactivo (General, Coding, Multimodal, OpenRouter, Gratis/Precio) |
| `/buscar <modelo>` | **0 tokens** | Posición en todos los rankings, ELO y precio por millón de tokens |
| `/chart` | **0 tokens** | Tarjeta visual PNG con el gráfico ELO actual (QuickChart) |
| `/alertas` | **0 tokens** | Configurar filtro de notificaciones (*Todas*, *Top-1*, *Coding*, *Pausa*) |
| `/hoy` | **Cacheado (1/snapshot)** | Briefing ejecutivo del día: rankings + GitHub + HF + HN |
| `/status` | **0 tokens** | Salud de fuentes, proveedores configurados y presupuesto interno LLM restante |
| `/subscribe` / `/unsubscribe` | **0 tokens** | Alta o baja de alertas automáticas |
| `/olvidar` | **0 tokens** | Borra el historial conversacional de este chat |
| `/forceupdate` | *Solo Admin* | Fuerza actualización manual protegida por `CHAT_ID` y lock de concurrencia |
| `@TuBot <consulta>` | **0 tokens** | **Modo Inline**: úsalo desde cualquier grupo de Telegram |
| *(texto libre)* | **1 llamada** | Pregunta abierta al analista IA con rate limit por usuario |
| *(audio / nota de voz)* | **1 llamada** | 🎙️ Envía un audio: se transcribe (Groq Whisper → Gemini) y responde como texto libre |

`/forceupdate` requiere que `ADMIN_USER_ID` contenga el ID numérico de tu cuenta de Telegram. `CHAT_ID` es el chat privado al que se envían avisos administrativos; ambos valores pueden coincidir en un chat privado, pero no son necesariamente lo mismo si usas grupos.

### Activar Turso en Render

La integración ya está implementada en el código y usa la API HTTP de libSQL, así que no hay que instalar una dependencia adicional. Para activarla:

1. Crea una base de datos en tu cuenta de Turso y genera un **database auth token** con permisos de lectura y escritura.
2. Copia la URL de la base (normalmente con esquema `libsql://`) y guarda URL y token como secretos en Render → servicio → **Environment**:
   - `TURSO_DATABASE_URL` = URL de la base
   - `TURSO_AUTH_TOKEN` = token generado (secreto; no lo compartas ni lo pongas en el repositorio)
3. Guarda los cambios y despliega el código que contiene esta integración. El workflow de Actions comprueba lectura y escritura antes de ejecutar; en Render revisa `/status` y los logs (`/health` solo indica disponibilidad). “Configurado” por sí solo no confirma persistencia operativa.

La integración crea el esquema al arrancar y replica las nuevas escrituras. En la topología Actions + webhook, Turso es obligatorio y autoritativo: SQLite local y el JSON de la rama `data` son solo fallbacks/secundarios. No importa automáticamente todo el histórico SQLite preexistente; conserva una copia antes de cambiar o eliminar el servicio local.

## 🌐 Endpoints Públicos (Dashboard & Open Data)

| Ruta | Descripción |
|------|-------------|
| `/dashboard` | Monitor interactivo con buscador, pestañas, gráfica ELO y radar Gratis/Precio (compatible con Telegram Mini App) |
| `/api/rankings` | Último snapshot completo normalizado en JSON |
| `/api/freshness` | Captura, edad, estado y último error por fuente (no equivale a fecha upstream) |
| `/api/models/search?q=claude` | Buscador transversal de modelos y precios |
| `/api/value-leaders` | Índice Calidad/Precio (ELO vs $/1M tok) y modelos API `$0` |
| `/api/elo-history?source=arena&category=Text` | Series temporales para gráficas |
| `/api/chart.svg?source=arena&category=Text` | Gráfico SVG dinámico listo para incrustar en README o web |
| `/api/badge/arena` | Endpoint JSON compatible con Shields.io (`https://img.shields.io/endpoint?url=...`) |
| `/feed.xml` | Feed RSS 2.0 de cambios detectados (conecta gratis con Slack, Discord, Feedly o n8n) |

## 💸 Publicación con tiers gratuitos (sujetos a límites y cambios)

1. **Persistencia compartida → [Turso](https://turso.tech)**:
   - Configura `TURSO_DATABASE_URL` y `TURSO_AUTH_TOKEN` en Actions y Render. Es obligatorio para compartir snapshots, suscriptores, historial, caché y límites entre los procesos; conserva respaldos.
2. **LLM → Google Gemini en Actions**:
   - Configura `GEMINI_API_KEY`. El workflow no pasa claves de Groq ni OpenRouter; el chat local conserva los fallbacks opcionales si los configuras.
3. **Difusión eficiente → Canal Público de Telegram**:
   - Crea un canal, añade el bot como administrador y define `PUBLIC_CHANNEL_ID`. Una publicación evita enviar un mensaje individual a cada lector del canal; las alertas personalizadas sí tienen coste de envío por chat y límites de Telegram.
4. **Activar Modo Inline, Mini App y webhook en `@BotFather`**:
   - Envía `/setinline` a `@BotFather` para habilitar `@TuBot <modelo>` en cualquier grupo.
   - Define `PUBLIC_URL=https://tu-dominio-https` o usa `RENDER_EXTERNAL_URL` de Render. El bot registra `/telegram-webhook` con `WEBHOOK_SECRET` y muestra el botón **📱 Abrir Dashboard Interactivo**.
5. **Hosting gratuito sin keep-alive**:
   - `.github/workflows/daily_scrape.yml` pide scraping cada hora y entrega el reporte diario cuando toca. GitHub `schedule` es *best-effort* y puede retrasarse bajo carga; no garantiza una hora exacta.
   - Render Free atiende Telegram por webhook y puede dormir entre mensajes. No hay self-ping, `keep_alive.yml`, `BOT_URL` ni cron-job.org que consuman horas manteniendo el servicio despierto.
   - Revisa los planes y límites actuales de Render, Turso y Google AI Studio; ningún tier gratuito garantiza uptime o coste cero permanente. Suspende los servicios gratuitos que no uses y sigue la guía [DEPLOY_24_7_GRATIS.md](DEPLOY_24_7_GRATIS.md).

## 📄 License

**Current release: PolyForm Noncommercial License 1.0.0.** The original Ranking-IA code in the current release is available for noncommercial use only. Commercial use requires separate written permission. See [LICENSE](LICENSE) for the governing terms.

**Historical copies:** copies obtained before the licensing transition were granted under MIT and retain those earlier permissions. See [LICENSING-TRANSITION.md](LICENSING-TRANSITION.md) and [LICENSE-MIT-LEGACY](LICENSE-MIT-LEGACY).

Third-party components retain their own licenses. This repository is source-available under a noncommercial restriction; it is not Open Source under the OSI definition.

## 👨‍💻 Autor

Desarrollado por **Charli Rodríguez — Charli AI**.

- Portafolio: https://charli-ai-portfolio.vercel.app
- GitHub: https://github.com/CharlyCyber
