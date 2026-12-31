# Despliegue gratuito: GitHub Actions + Render Free + Turso

Esta guía describe la topología sin *keep-alive*: **GitHub Actions** programa el
scraping y el reporte diario, **Render Free** atiende Telegram por webhook y
**Turso** comparte el estado entre ambos procesos. No se usan self-pings,
`keep_alive.yml`, `BOT_URL` ni cron-job.org.

> **Durante la migración:** suspende `ranking-ia-agent` en Render
> (**Settings → Suspend service**) y no lo reactives hasta haber configurado y
> probado el webhook y Turso.

## 1. Arquitectura

```text
GitHub Actions (cron horario)
  ├─ scraping de rankings y tendencias
  ├─ persistencia en Turso
  └─ reporte diario /hoy cuando toca (09:00 UTC por defecto)

Render Free (una instancia)
  └─ Telegram → HTTPS /telegram-webhook → handlers del bot
       /hoy, /menu, modo inline y chat conversacional

Turso (fuente autoritativa compartida)
  snapshots, cambios, suscriptores, historial, caché, límites y fecha del reporte
```

El webhook no mantiene long polling. Render puede dormir el servicio entre
mensajes; Telegram conserva las actualizaciones pendientes y reintenta durante
el arranque. El despertar y el tiempo de respuesta dependen de Render y de la
red, por lo que no se garantiza uptime ni una latencia concreta con un plan
gratuito. GitHub `schedule` también es *best-effort*: puede retrasarse bajo carga.

## 2. Configura Turso primero

1. Crea una base en Turso y genera un token con permisos de lectura/escritura.
2. Guarda en los secretos de GitHub Actions y de Render:
   - `TURSO_DATABASE_URL` (puede usar `libsql://`)
   - `TURSO_AUTH_TOKEN`
3. El workflow comprueba lectura y escritura antes de scraping y falla si Turso
   no está configurado o no responde. No uses SQLite local como sustituto en ese
   despliegue: los dos procesos necesitan la misma base.
4. El esquema se crea automáticamente. Conserva una copia de seguridad antes de
   migrar datos locales; este cambio no importa automáticamente todo el SQLite
   histórico.

El JSON de la rama `data` se mantiene solo como respaldo secundario. Turso es la
fuente autoritativa para snapshots, suscriptores, cambios, caché, límites LLM y
`last_daily_report_date`. Si Turso está vacío, el primer seed elige el snapshot
más reciente entre SQLite local y JSON; un snapshot remoto existente siempre
tiene prioridad sobre las copias locales.

## 3. Render Free

1. En Render crea un **Blueprint** desde `render.yaml` o un Web Service Docker con
   el mismo repositorio. Plan **Free**, **1 instancia**, health check `/health`.
2. Configura los secretos:
   - `TELEGRAM_TOKEN`
   - `GEMINI_API_KEY`
   - `CHAT_ID` y, opcionalmente, `ADMIN_USER_ID`
   - `PUBLIC_CHANNEL_ID` si quieres publicar en un canal
   - `TURSO_DATABASE_URL` y `TURSO_AUTH_TOKEN`
   - `WEBHOOK_SECRET` con un valor largo y aleatorio
   - `PUBLIC_URL` solo si quieres un dominio propio; si no, Render proporciona
     `RENDER_EXTERNAL_URL` y el código lo detecta automáticamente.
3. No configures `BOT_URL`, `SELF_PING_INTERVAL` ni una tarea externa que llame a
   `/health`. El archivo `.github/workflows/keep_alive.yml` ya no existe.
4. Despliega y revisa los logs. El bot debe registrar
   `https://<servicio>/telegram-webhook` con el secreto configurado. `/health`
   devuelve `webhook_active: true` cuando el puente está listo.
5. En `@BotFather`, comprueba `/setinline` para el modo inline y `/setwebhook` si
   necesitas diagnosticar el registro manual. No ejecutes otra instancia con el
   mismo token: Telegram solo admite un consumidor del webhook.

## 4. GitHub Actions

En **Settings → Secrets and variables → Actions** configura los mismos secretos
necesarios para el scraping y el envío:

- `TELEGRAM_TOKEN`, `CHAT_ID`, `PUBLIC_CHANNEL_ID`
- `GEMINI_API_KEY`
- `TURSO_DATABASE_URL`, `TURSO_AUTH_TOKEN`
- opcionales: `ARTIFICIAL_ANALYSIS_API_KEY`, `GITHUB_TOKEN`

`daily_scrape.yml` pide una ejecución cada hora. Las revisiones guardan los
cambios sin broadcasts intermedios; `src.daily_report --if-due` genera y entrega
el briefing una vez al día a partir de `DAILY_BRIEF_HOUR` (09:00 UTC por defecto).
Puedes definir la variable de repositorio `DAILY_BRIEF_HOUR` para cambiar la hora.
El control de fecha vive en Turso para evitar duplicados entre ejecuciones.

En este workflow las llamadas de LLM usan **Google Gemini** mediante
`GEMINI_API_KEY`; no se pasan las claves de Groq ni OpenRouter. El modo webhook
tampoco activa esos fallbacks para generar texto, aunque puede conservar Groq
para transcribir audio. La cuota y los modelos disponibles dependen de Google AI
Studio. El chat y `/hoy` conservan su caché y respuesta determinista si el
proveedor no está disponible.

## 5. Verificación antes de reactivar

- Ejecuta `ruff check .` y `pytest -q`.
- Haz un `workflow_dispatch` de **Hourly Rankings & Daily Report** **antes de
  reactivar Render** y revisa que Turso, el scraping y el reporte terminen
  correctamente. Así Actions puede inicializar una base vacía con el respaldo
  más reciente antes de que el webhook haga lecturas.
- Envía un `/hoy`, una consulta de chat y una consulta inline real a Telegram.
- Comprueba que no hay ningún ping periódico y que Render puede dormir el servicio.
- Suspende los otros servicios gratuitos que no uses para no consumir las horas del
  workspace. Reactiva `ranking-ia-agent` solo después de estas comprobaciones.

## Desarrollo local

Para usar long polling local, deja vacías `PUBLIC_URL`, `RENDER_EXTERNAL_URL` y
`SPACE_HOST`; `APP_MODE=all` arranca bot y dashboard. `APP_MODE=web` sirve solo la
web. En local Turso puede ser opcional, pero en la topología Actions + Render es
obligatorio.
