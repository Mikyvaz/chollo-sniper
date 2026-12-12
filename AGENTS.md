# AGENTS.md — Reglas operativas

Lee este archivo al empezar cada sesión. Contexto técnico: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) (módulos, embudo, esquema de BD, retención). Estado y siguientes pasos: [`docs/ROADMAP.md`](docs/ROADMAP.md); actualízalo al cerrar cada bloque de trabajo.

## 🚨 Entorno remoto (Samba + SSH)

El proyecto reside en el servidor Linux `miky-p6657es` (`100.114.8.117`). Desde el portátil se accede mediante un montaje en red (Samba SMB). Comprueba primero en qué entorno estás.

| | Desarrollo | Producción |
|---|---|---|
| Linux | `/home/miky/wallapop-sniper-dev` (git worktree, rama de trabajo) | `/opt/wallapop-sniper` (también bind en `/home/miky/opt_servidor`) |
| Windows | `Z:\wallapop-sniper-dev` | `Z:\opt_servidor` |
| Qué es | Donde se edita, se prueba y se hace commit | Una **etiqueta** desplegada (`git describe`), sin cambios locales |
| Datos | Sin `data/`, sin `.env`, sin `kits/` | `data/` (BD, `config.json` en vivo, copias), `.env`, `kits/` |

- **Nunca edites archivos en producción.** Todo cambio se hace en desarrollo, se prueba con `tools/run_isolated.sh` (código de desarrollo + copia de la BD de producción, sin red ni secretos) y se lleva a producción con `tools/deploy.sh <etiqueta>`. **Desplegar es decisión del usuario.**
- **La configuración en vivo es `data/config.json`** (estado, no versionado). La edita el bot (`/radares`) y cada guardado deja una versión en `data/config_history/`. Repositorio → producción: `python3 -I tools/config_diff.py` (diferencias) y `--apply` (exige que `config.json` esté en un commit). Producción → repositorio: `--pull` y commit.
- **Copias:** `tools/backup_db.py` a las 04:00 (cron del host) en `data/backups/{daily,weekly,manual}`; el portátil se las trae con `tools/pull_backups.ps1`.

### Reglas obligatorias

0. **Comprueba el entorno antes de ejecutar** (sistema operativo, hostname y si existe `/opt/wallapop-sniper`); la ruta de trabajo puede ser un montaje Samba. En Linux con hostname `miky-p6657es`, ejecuta directamente: tests y herramientas desde desarrollo, `docker compose` solo desde `/opt/wallapop-sniper`. Si no puedes determinar el entorno, no ejecutes runtimes ni builds hasta aclararlo.
1. **Prohibido ejecutar herramientas de ejecución/build en Windows** (`python`, `pip`, `pytest`, `docker`, `npm`…). Las dependencias y el runtime están en el servidor.
2. **Desde el portátil, todo comando va por SSH** con el alias `servidor`:
   `ssh servidor "cd /home/miky/wallapop-sniper-dev && tools/run_isolated.sh -m unittest discover -s tests/unit -p 'test_*.py'"`
3. **Rutas:** desarrollo `\\100.114.8.117\Descargas_Servidor\wallapop-sniper-dev` (`Z:\wallapop-sniper-dev`) → `/home/miky/wallapop-sniper-dev`; producción `\\100.114.8.117\Descargas_Servidor\opt_servidor` (`Z:\opt_servidor`) → `/opt/wallapop-sniper`, solo lectura por norma. Consultas sin efectos (`docker compose ps`, `docker logs`) se pueden lanzar en producción; recrear contenedores, solo con `tools/deploy.sh`.
4. **Edición de archivos:** directamente sobre las rutas Samba, siempre en la de **desarrollo**.
5. **Sesiones en paralelo:** cada una con su rama y su worktree (`git worktree add`); nunca se cambia de rama el checkout compartido `wallapop-sniper-dev`.

## Despliegue

1. Commit y etiqueta en desarrollo.
2. `tools/deploy.sh <etiqueta> --dry-run` y, con el visto bueno del usuario, `tools/deploy.sh <etiqueta>`: tests sobre la etiqueta, copia de la BD, checkout, `docker compose up -d --build --force-recreate --remove-orphans` y espera a *healthy*. Lánzalo desde el checkout de desarrollo con `main` al día, nunca desde la copia de `tools/` de producción, que es la de la etiqueta anterior.
3. Nunca `docker compose restart` a mano: se salta los tests, la copia y el registro en `data/deploys.log`.
4. Volver atrás: `tools/deploy.sh <etiqueta anterior> --skip-tests`.

## Invariantes (no romper)

1. **Sin `thinkingConfig` en Gemini API v1beta:** nunca dentro de `generationConfig` en las llamadas REST a `generativelanguage.googleapis.com`.
2. **Modelos:** `gemini-3.5-flash` solo para lote complejo **y** ticket ≥ 150 € (con `pro_model_enabled=True`); `gemini-3.5-flash-lite` para la Puerta 1 y el resto. Mantén siempre la cadena de respaldo a OpenRouter.
3. **Fail-open sin envenenar la caché:** si la IA falla por red o cuota, `prescreen_item_text` devuelve `"proceed"` **sin** guardarlo en `ai_prescreen_cache`.
4. **SQLite:** siempre `get_db()` (WAL y `busy_timeout=30000`); no compartas conexiones entre hilos sin lock.
5. **Valoraciones de Wallapop:** normaliza `0-100` a `0.0-5.0` antes de evaluar `SELLER_LOW_RATING`; «0 valoraciones» no es «mala puntuación».
6. **Thread-safety:** `AdaptiveRateLimiter`, `ParserHealthTracker` y los gestores de sesión usan `threading.Lock`.
7. **«Perfil no consultado» ≠ «0 valoraciones»:** si la plataforma no responde, `seller_reviews_count = None` y `seller_profile_status = "unavailable"` (solo suma `SELLER_PROFILE_UNKNOWN`, peso 1). Solo un `0` confirmado dispara las señales de cuenta nueva o fantasma o silencia el aviso.
8. **Tokens prioritarios** (`acquire_item_token`, `TokenBucket.acquire(priority=True)`) solo para la ficha o el perfil de un anuncio ya detectado; nunca para búsquedas, páginas extra ni reintentos.
9. **Avisos por la bandeja de salida (4A.2):** `send_discord_alert` confirma en **una** transacción la reclamación del aviso, `deals`, el contexto, la decisión del radar y un trabajo por destino en `notification_outbox` (Discord y, si `decide_alert_push` lo aprueba, ntfy); la entrega va después, sin transacción abierta, y cada destino es independiente (ntfy en su propio hilo, fuera del camino de Discord). Marca `ai_data["_ntfy_dispatched"]`; `send_one_tap_ntfy_alert` no lo duplica. Nada de secretos en los trabajos (webhook y tokens se leen del entorno al enviar). Tras un timeout no se repite a ciegas: Discord solo por el bot con el mismo `nonce`, ntfy solo si la caché del tema confirma que no llegó; si no se puede saber, `uncertain`. Nunca se promete «exactamente una vez».
10. **Recarga de configuración siempre con `load_config`** (`QueryScheduler(config_loader=load_config)`): un `json.load` a secas pierde la ampliación por `offer_scan_multiplier` y la unificación de listas negras.

## Validación antes de dar un cambio por terminado

```bash
python3 -m py_compile app/*.py tools/*.py
python3 -c "import json; c=json.load(open('config.json', encoding='utf-8')); print('Radares:', len(c['targets']))"
tools/run_isolated.sh -m unittest discover -s tests/unit -p 'test_*.py'
```

Los tests nuevos importan `_harness` lo primero (contenedor sin red, BD copiada, sin secretos). No hagas llamadas reales a IA ni a marketplaces desde los tests.
