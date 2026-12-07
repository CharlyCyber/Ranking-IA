<div align="center">
  <a href="https://unsplash.com/photos/turned-on-monitoring-screen-qwtCeJ5cLYs">
    <img src="https://images.unsplash.com/photo-1526628953301-3e589a6a8b74?auto=format&fit=crop&crop=entropy&w=1800&h=520&q=85&sat=-65&brightness=-10" alt="Panel de visualización de datos y tendencias para Ranking AI" width="100%" />
  </a>
</div>

<p align="center">
  <a href="https://github.com/CharlyCyber/Ranking-IA"><img src="https://img.shields.io/github/actions/workflow/status/CharlyCyber/Ranking-IA/ci.yml?branch=main&style=for-the-badge&label=CI&color=C7F36A&labelColor=111418" alt="CI" /></a>
  <a href="https://github.com/CharlyCyber/Ranking-IA"><img src="https://img.shields.io/github/stars/CharlyCyber/Ranking-IA?style=for-the-badge&color=C7F36A&labelColor=111418" alt="Stars" /></a>
  <a href="https://github.com/CharlyCyber/Ranking-IA"><img src="https://img.shields.io/github/license/CharlyCyber/Ranking-IA?style=for-the-badge&color=111418&labelColor=C7F36A" alt="License" /></a>
  <a href="https://github.com/CharlyCyber/Ranking-IA"><img src="https://img.shields.io/github/languages/top/CharlyCyber/Ranking-IA?style=for-the-badge&color=C7F36A&labelColor=111418" alt="Language" /></a>
</p>

<p align="center">
  <sub>Imagen de portada: <a href="https://unsplash.com/photos/turned-on-monitoring-screen-qwtCeJ5cLYs">Stephen Dawson / Unsplash</a> · Licencia Unsplash</sub>
</p>

<hr />

<div align="center">
  <img src="assets/readme-banner.svg" alt="" width="100%" />
  <h1>🏆 Ranking AI Agent v4 — Open &amp; Free AI Leaderboard Hub</h1>
  <p>
  <a href="https://github.com/CharlyCyber/Ranking-IA/actions/workflows/ci.yml"><img alt="CI" src="https://img.shields.io/github/actions/workflow/status/CharlyCyber/Ranking-IA/ci.yml?branch=main&amp;style=flat-square&amp;label=CI&amp;color=a8f01c&amp;labelColor=171c13" /></a>
  <img alt="Top language" src="https://img.shields.io/github/languages/top/CharlyCyber/Ranking-IA?style=flat-square&amp;color=a8f01c&amp;labelColor=171c13" />
  <img alt="Stars" src="https://img.shields.io/github/stars/CharlyCyber/Ranking-IA?style=flat-square&amp;color=a8f01c&amp;labelColor=171c13" />
  <img alt="Last commit" src="https://img.shields.io/github/last-commit/CharlyCyber/Ranking-IA?style=flat-square&amp;color=a8f01c&amp;labelColor=171c13" />
  </p>
</div>


Plataforma abierta y gratuita (Bot de Telegram + Dashboard Web / Mini App + API Abierta + RSS) que, mientras el bot está desplegado y despierto, revisa **cada hora (objetivo configurable) rankings, precios y tendencias de modelos de IA**; la frescura real depende de cuándo publiquen las fuentes upstream y de que el hosting no se duerma, con **digest diario** (máximo 1 aviso cada 24 h; solo los repos virales avisan al instante), **briefing matutino cacheado** (`/hoy`), **menús instantáneos a 0 tokens** y **Modo Inline** para compartir comparativas en cualquier grupo.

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
  - **Failover multi-proveedor para usar free tiers cuando estén disponibles**: cascada automática **Google Gemini** → **Groq** → **OpenRouter `openrouter/free`** (router gratuito dinámico; modelos configurables por variables de entorno).
  - **Defensa Anti-Prompt-Injection & Sanitizador HTML**: separación estricta de `system_instruction`, aislamiento `<untrusted_data>` para textos de GitHub/HN y whitelist HTML con cierre automático de etiquetas.
- **Base técnica para uso público; escala según los límites de hosting y proveedores**:
  - **Persistencia remota opcional con Turso/libSQL** vía HTTP API sin dependencias extra (permite persistir suscriptores en despliegues con disco efímero si el servicio remoto está disponible y configurado).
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
├── db.py          # SQLite WAL concurrente + sincronización opcional con Turso Cloud (HTTP Pipeline)
├── web.py         # Dashboard Web / Telegram Mini App + API REST + RSS + Badges
└── keepalive.py   # Servidor web + healthcheck externo/local
```

## 🕒 Frescura, conversación y despliegue escalable

- El worker intenta revisar fuentes cada hora (`UPDATE_INTERVAL_MINUTES=60`), pero **no puede garantizar que los datos upstream cambien cada hora**. Cada respuesta conversacional incluye hora del snapshot, fuentes disponibles y aviso si el snapshot supera 5 minutos o contiene fuentes stale.
- **Digest diario anti-spam**: el bot envía como máximo 1 aviso cada `ALERT_COOLDOWN_HOURS` (24 h por defecto). Los cambios intermedios se guardan y aparecen en `/hoy` y en el briefing diario, sin mensajes intermedios. La excepción viral exige un repo recién descubierto con `VIRAL_MIN_STARS=10000` estrellas o uno conocido con `VIRAL_ACCEL_STARS=2000` estrellas nuevas en 24 h. Un repo ya notificado no puede saltarse el cooldown otra vez durante 24 h, aunque cambie su delta o se reinicie el bot; esta marca se guarda tras una entrega confirmada en `app_state` (persistente entre despliegues si usas Turso). Pon `ALERT_COOLDOWN_HOURS=0` solo si quieres avisos instantáneos.
- **Fusible de envíos** (best-effort): como máximo `MAX_BROADCASTS_PER_DAY` (5) envíos automáticos —alertas, briefing diario y resumen semanal— en 24 h, aunque falle la lógica de alertas. Cada envío cuenta 1 aunque llegue a varios suscriptores; los intentos que no llegan a nadie no consumen cupo. Si se alcanza, el bot deja de enviar y avisa una sola vez al admin: un bug futuro cuesta 5 mensajes, no 60. Límites: la reserva es atómica dentro del proceso del bot (no entre procesos distintos) y, si la base de datos falla, se permite el envío para no dejar el bot mudo.
- **Fuentes caídas a la vista**: el briefing diario y el resumen semanal señalan las fuentes que llevan `STALE_ALERT_DAYS` (3) días o más sin datos nuevos.
- **Canary semanal** (`.github/workflows/source_canary.yml`): cada lunes ejecuta las fuentes contra las webs reales (`python -m src.canary`) con las mismas reglas de validación que el bot (p. ej. mínimo de modelos por ranking). Abre un issue si alguna fuente obligatoria falla o si el propio canary no puede ejecutarse, y lo cierra cuando todo vuelve a funcionar. Excepciones: una semana sin repos de IA en GitHub es válida, y Hugging Face es complementaria (se informa, pero no abre issue). Los tests unitarios usan capturas guardadas y no detectan cambios de formato de las webs.
- **Dependabot** (`.github/dependabot.yml`): un PR semanal agrupado con las actualizaciones minor/patch de Python (las major llegan por separado) y uno mensual agrupado de GitHub Actions. Playwright se excluye: su versión debe coincidir con la imagen base del `Dockerfile` y se actualiza a mano.
- **Configuración en un solo sitio**: `src/config.py` es la única fuente de verdad de variables de entorno, valores por defecto, versión (`APP_VERSION`, igual que `pyproject.toml`), URLs y nombres de las fuentes. `render.yaml` solo declara secretos y el `Dockerfile` solo lo propio de la imagen (`SKIP_CHROMIUM_INSTALL`, `PORT`). `tests/test_config_consistency.py` falla si vuelve a aparecer una copia, o si `.env.example` documenta un default distinto del real.
- Con `TAVILY_API_KEY`, las preguntas abiertas consultan la web bajo demanda, aportan hasta tres textos extraídos de página cuando el proveedor los devuelve (si no, fragmentos) como evidencia no confiable y enlazan solo citas `[S1]`…`[S5]` que devuelve el buscador; una consulta idéntica se cachea cinco minutos. Configura `LIVE_SEARCH_DAILY_LIMIT`; sin clave, con cuota agotada o si falla el proveedor, el bot lo indica y limita la respuesta a los datos disponibles. La pregunta se envía al proveedor de búsqueda y al proveedor LLM configurado: no envíes información sensible. Ver resultados no equivale a verificar la fuente primaria.
- El chat conserva hasta 20 mensajes por conversación y los limpia tras 7 días. `/olvidar` borra el historial del chat. Las respuestas se fundamentan en el snapshot disponible; si un dato no está ahí, el bot debe indicarlo en vez de inventarlo.
- Para desplegar varias réplicas web y un solo bot/worker: configura `APP_MODE=bot` en el worker y sirve el dashboard con `gunicorn --bind 0.0.0.0:$PORT --workers 2 --threads 4 src.keepalive:flask_app`. Configura Turso para compartir snapshots, historial y límites LLM/usuario entre procesos. La API tiene rate limit básico por proceso; para varias réplicas, añade límites globales en CDN/API gateway. Conserva una sola instancia bot que haga polling.
- El modo por defecto `APP_MODE=all` mantiene el despliegue antiguo de una instancia. `APP_MODE=web` queda disponible para pruebas locales; para producción, usa Gunicorn.
- `openrouter/free` enruta a un modelo gratuito disponible en el momento de la llamada; Gemini, Groq y los fallbacks son configurables con `GEMINI_MODELS`, `GROQ_MODELS` y `OPENROUTER_FREE_MODELS`. La cuota gratuita, disponibilidad, modelos concretos y condiciones dependen de cada proveedor.

### Si recibes «🧯 Fusible de envíos activado»

El bot ha agotado el cupo compartido de alertas, briefing diario y resumen semanal; **no ha dejado de recopilar datos**. `/hoy` sigue disponible. La ventana es móvil, no un día de calendario: los huecos se recuperan automáticamente cuando los envíos cumplen 24 h. El aviso al admin también se limita a uno cada 24 h. No hace falta reiniciar ni borrar el estado.

Antes de subir `MAX_BROADCASTS_PER_DAY`:

1. En Render → servicio → **Logs**, busca `Repo viral detectado`, `📣` y `Fusible de envíos` durante las últimas 24 h. Comprueba también el workflow **AI Rankings Backup & Failover** si asumió los envíos.
2. Revisa que `ALERT_COOLDOWN_HOURS` no esté a `0` y que solo haya una instancia del bot. Cinco envíos pueden ser legítimos con varios repos virales distintos, pero no deberían ser repeticiones horarias del mismo repo.
3. Si inspeccionas la BD, `app_state.send_guard_log` contiene las reservas recientes (`at`, `kind`: `alert`, `briefing`, `weekly`), `last_broadcast_at` el cooldown general y `repo_alerts_sent_at` el cooldown por repo. No publiques tokens ni credenciales al compartir registros.

El tamaño total de un repo conocido no basta para declarar cada incremento como viral. Además, el delta móvil de 24 h puede seguir por encima del umbral en revisiones sucesivas: por eso se deduplica por identidad del repo, no solo por el texto cambiante del resumen. El fusible global se mantiene como última protección.

## 🚀 Setup local rápido

```bash
# 1. Dependencias
pip install -r requirements-dev.txt
python -m playwright install --with-deps chromium

# 2. Configuración
cp .env.example .env   # rellena TELEGRAM_TOKEN, GEMINI_API_KEY, CHAT_ID, ADMIN_USER_ID y opcionalmente TAVILY_API_KEY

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
3. Guarda los cambios y despliega el código que contiene esta integración. Tras el reinicio, `/status` debe indicar que la prueba remota de lectura/escritura funcionó; “configurado” por sí solo no confirma persistencia operativa. Si falla, el bot mantiene SQLite local como fallback y lo indicará.

La integración crea el esquema al arrancar y replica las nuevas escrituras. No importa automáticamente todo el histórico SQLite preexistente a Turso; conserva una copia antes de cambiar o eliminar el servicio local. Comprueba el estado después del despliegue.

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

1. **Persistencia remota → [Turso](https://turso.tech) u otra base compatible**:
   - Revisa los planes actuales y configura `TURSO_DATABASE_URL` y `TURSO_AUTH_TOKEN`. Es necesario para compartir datos entre réplicas; conserva respaldos.
2. **Failover de IA → Gemini, Groq y OpenRouter**:
   - Configura las claves de los proveedores que decidas usar. La cascada intenta alternativas, pero no puede asegurar disponibilidad ni evitar que todos los free tiers se agoten.
3. **Difusión eficiente → Canal Público de Telegram**:
   - Crea un canal, añade el bot como administrador y define `PUBLIC_CHANNEL_ID`. Una publicación evita enviar un mensaje individual a cada lector del canal; las alertas personalizadas sí tienen coste de envío por chat y límites de Telegram.
4. **Activar Modo Inline y Mini App en `@BotFather`**:
   - Envía `/setinline` a `@BotFather` para habilitar `@TuBot <modelo>` en cualquier grupo.
   - Define `PUBLIC_URL=https://tu-dominio-https` para que aparezca automáticamente el botón **📱 Abrir Dashboard Interactivo** dentro de Telegram.
5. **Hosting**:
   - El workflow `.github/workflows/daily_scrape.yml` es un **respaldo best-effort, no horario**: aunque su cron pide una ejecución cada hora, GitHub no garantiza los horarios de `schedule` (documenta que pueden retrasarse o descartarse cuando hay mucha carga). En este repo se ha **observado 1 ejecución al día** en diciembre de 2026 (de 2 a 5 al día en noviembre); GitHub no documenta un límite concreto, así que la cifra puede variar. Sirve para no perder el día si el bot cae, no para tener datos al minuto.
   - **Qué mantiene despierto Render Free**: Render duerme un servicio gratuito tras 15 min sin tráfico entrante. El propio bot se hace un *self-ping* cada 5 min a su URL pública (`PUBLIC_URL`, o `RENDER_EXTERNAL_URL`, que Render define solo). Esa petición entra por el proxy de Render, cuenta como tráfico y evita que se duerma.
   - `.github/workflows/keep_alive.yml` es solo un **respaldo** (se han observado 1–2 ejecuciones al día, no cada 14 min): si el servicio llegara a dormirse, el self-ping ya no puede despertarlo, y este workflow puede despertarlo; por lo observado, tardaría en torno a un día, pero GitHub no garantiza el horario y podría retrasarse o no ejecutarse. Para que despierte en minutos, añade un ping externo como [cron-job.org](https://cron-job.org) (ver [DEPLOY_24_7_GRATIS.md](DEPLOY_24_7_GRATIS.md)).
   - **Horas gratuitas**: Render da 750 h al mes por workspace, y un servicio despierto 24/7 consume como mucho 744 h (mes de 31 días). Cabe **un solo** servicio gratuito siempre despierto; las horas solo se consumen mientras un servicio está en marcha, pero si tienes dos despiertos 24/7 en el mismo workspace se agotan y Render suspende todos los servicios gratuitos hasta el mes siguiente.
   - Elige un proveedor Docker según sus condiciones, recursos y políticas actuales. Para crecer, separa un único worker Telegram y las réplicas web; configura Turso y un CDN/API gateway.

## 📄 Licencia

[MIT](LICENSE)


## 👨‍💻 Autor

Desarrollado por **Charli Rodríguez — Charli AI**.

- Portafolio: https://charli-ai-portfolio.vercel.app
- GitHub: https://github.com/CharlyCyber
