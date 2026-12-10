# Arquitectura

Detector de chollos 24/7 en **Wallapop** (ES e IT) y **Vinted** (UE), centrado en consolas, videojuegos y tecnología de alta liquidez. Cruza cada anuncio con los precios de compra de **CeX** (efectivo y vale) y con el valor de reventa entre particulares, filtra fraudes con reglas deterministas, evalúa texto y fotos con IA y avisa por **Discord** y **ntfy**.

Las reglas de operación (entorno, despliegue, invariantes) están en [`AGENTS.md`](../AGENTS.md). Los datos de rendimiento y el plan de trabajo, en [`SNIPER_V2_BASELINE.md`](SNIPER_V2_BASELINE.md) y [`ROADMAP.md`](ROADMAP.md).

## Estructura del repositorio

```
app/              Código de los servicios (en el contenedor queda plano en /app)
tools/            Despliegue, copias, aislamiento de tests e informes de solo lectura
tests/unit/       Suite unitaria (siempre con tools/run_isolated.sh)
docs/             Arquitectura, hoja de ruta y diagnóstico V2
config.json       Configuración revisada (la de producción es data/config.json)
Dockerfile, docker-compose.yml, requirements.txt
```

## Servicios (`docker-compose.yml`, imagen `boti-sniper:v4.1`)

| Contenedor | Entrada | Qué hace |
|---|---|---|
| `wallapop-sniper` | `app/sniper.py` | Escáner de Wallapop. También lanza el mantenimiento de la BD y la sincronización del espejo CeX cada 6 h. |
| `vinted-sniper` | `app/vinted_sniper.py` | Escáner de Vinted (cookies de sesión, envío por país, ficha del vendedor). |
| `relister-bot` | `app/bot.py` | Bot de Discord: comandos (`/radares`, `/cartera`, `/estado`, `/costes`, `/calificar`, `/resultados`…), resumen diario a las 21:00 y botones de las alertas. |
| `outcome-tracker` | `app/outcome_tracker.py` | Vuelve a consultar cada alerta a los 15 min, 1 h, 3 h, 6 h, 24 h y 72 h y comprueba la muestra antifraude a las 24 h. |

Todos montan `data/` (BD, logs, configuración en vivo) y cada `.py` de `app/` en solo lectura (un módulo nuevo necesita su línea en los cuatro servicios; `test_deploy_modules` lo comprueba). El *healthcheck* comprueba el latido `/tmp/heartbeat` (< 5 min).

## Módulos (`app/`)

| Módulo | Rol |
|---|---|
| `core_engine.py` | Núcleo: BD (`init_db`, `get_db`, `run_db_maintenance`), `load_config`, CeX (`fetch_cex_live`, espejo `cex_catalog_mirror`), umbrales (`resolve_min_profit`), filtros (`passes_filters`), Puerta 1 (`prescreen_item_text`), Puerta 2 (`analyze_and_generate_kit`), valoración y niveles (`evaluate_deal_math_and_score`, `classify_deal_tier`), extras de lote (`evaluate_bundle_cex_bonus`), deduplicación semántica y alertas (Discord, ntfy, `decide_alert_push`). |
| `ai_accounting.py` | Contabilidad de IA (F0.3), sin dependencias: tarifas oficiales por id exacto con vigencia y fuente, normalización del uso de Gemini y OpenRouter, precio por llamada (estimado, confirmado, no verificado, desconocido o sin consumo), esquema aditivo, agregación diaria, histórico sin duplicidades, informe (`/costes`, `cost_report.py`) y conciliación con extractos. 4A.1: reserva atómica del presupuesto (`reserve_budget`, `settle_reservation`, `sweep_expired_reservations`) y gasto efectivo `budget_spend` = comprometido (legacy corregido) + reservas pendientes. |
| `evaluation_state.py` | 4A.1, sin dependencias: observación global del anuncio (precio, disponibilidad, huella del contenido, veredicto común), decisión y estado de evaluación **por radar** (`radar_evaluations`), aplazados persistentes con backoff y caducidad, reclamaciones con concesión y aviso único entre radares y procesos (`notification_claims`). |
| `sniper.py` / `vinted_sniper.py` | Captura y embudo por plataforma. |
| `text_rules.py` | Normalización y clasificador determinista consola / juego suelto / accesorio (`classify_console_listing`). |
| `fraud_signals.py` | Antifraude de coste cero: perfil del vendedor (`enrich_seller_profile`), reputación, coherencia de precio, teléfonos camuflados y huellas de imagen. |
| `antiban.py` | Rate limiter adaptativo, salud de parsers, `TokenBucket` y `QueryScheduler` (cadencias por cuota, reparto adaptativo; estado en `data/scheduler_state.<plataforma>.json`). |
| `http_client.py` | Cliente HTTP sobre `curl_cffi` con timeouts, reintentos y pausas compartidas por plataforma (`Retry-After`). |
| `outcome_tracker.py` | Seguimiento de alertas y de la muestra antifraude; edita en Discord las alertas reservadas o vendidas. |
| `bot.py` | Bot de Discord. |
| `logger.py` | Logs y métricas JSONL (`data/logs/metrics.<servicio>.jsonl`). |
| `healthcheck.py` | Control de salud de Docker. |

## Embudo de un anuncio

1. **Captura:** cada consulta se sondea según `QueryScheduler` (`config.json → scheduling`). Si la cuota (`rate_per_s`) no da para todas, todas las cadencias se alargan en la misma proporción. La 2.ª página de Wallapop se deja de pedir en consultas que la traen vacía (`SecondPagePolicy`).
2. **Puerta 0, observación y filtros locales:** `evaluation_state.observe` anota el anuncio en `market_seen_items` (solo si es nuevo o cambia precio, disponibilidad o huella) y `decide` resuelve por radar: nuevo, rebaja (15 % y 10 €), cruce de un tope del radar, fin de reserva, cambio de contenido (≤ 3), aplazado vencido o nada; reservado, vendido y veredicto común (fraude, sin envío) no se evalúan. `plan` ordena lo nuevo y añade como mucho 3 aplazados; `claim` reclama la evaluación (*compare-and-set*, concesión de 5 min). Después, `passes_filters` + `text_rules` (juegos y accesorios sueltos fuera), rango de precio, `global_blacklist` y la lista negra del radar. Cada salida del embudo cierra la evaluación (`reject`/`approve`/`defer`/`unavailable`) con su etapa y motivo.
3. **Cola *fast-lane*:** primero el mayor descuento relativo (`price / max_price`).
4. **Vendedor y antifraude:** `enrich_seller_profile` (Wallapop 0-100 → 0-5), `seller_reputation`, cuentas nuevas sin ventas, caja vacía y fotos reutilizadas (`seen_image_hashes`). `should_block` o riesgo ≥ 4 descarta sin gastar IA; el 10 % se guarda en `fraud_samples` para medir falsos positivos.
5. **Alerta *flash*** (`notifications.flash_mode`, `off` por defecto): antes de la IA, si `price <= direct_buy_max_price` y el vendedor es fiable.
6. **Pre-CeX:** `pre_gate_cex_offer_margin` contra el espejo local con el umbral de `resolve_min_profit`.
7. **Puerta 1 (texto):** `prescreen_item_text` con `gemini-3.5-flash-lite` (respaldo OpenRouter), en caché `ai_prescreen_cache`. Toda llamada de pago pasa por `ai_gateway_call` (un test recorre el AST): antes de cada intento reserva su cota en `ai_budget_reservations` (`BEGIN IMMEDIATE`, sin transacción abierta durante la red) y anota el intento en `ai_cost_log` con el anuncio (`item_key`) y su `reservation_id`, liquidando la reserva en la misma transacción. Sin presupuesto, cuota o IA, el anuncio queda aplazado para ese radar (nunca rechazado).
8. **Deduplicación semántica:** embeddings locales de 64 dimensiones (hashing, coste 0) por vendedor y entre plataformas.
9. **Puerta 2 (visión):** hasta 3 fotos a `ai.image_max_dim` (384 px, JPEG Q76); estado, originalidad, extras y modelo. `select_multimodal_model` solo usa `gemini-3.5-flash` en lotes complejos de ≥ 150 €.
10. **Valoración:** CeX (efectivo/vale/venta) + extras de lote + valor P2P → nota y **nivel** (1 arbitraje CeX, 2 chollo P2P con colchón CeX, 3 reventa P2P). Los radares `alert_rule: "price_cap"` (componentes, HDD) aprueban por tope de submodelo.
11. **Alerta:** `claim_notification` reclama el aviso del anuncio (48 h; si otro radar o proceso ya lo tiene, se cierra como `notified_elsewhere`); `deals` + `price_history`; Discord con botones y ntfy de un toque.

### Presupuesto de IA (4A.1)

- Cifra única para el cortafuegos, `/costes` y `cost_report.py`: gasto **comprometido** (filas F0.3 por su `usd`; filas legacy, `cost_status` NULL, por el máximo entre lo registrado y la tarifa verificada o la cota) + **reservas pendientes**. Lo registrado se muestra aparte (`month_logged`).
- `reserve_budget` comprueba mes y día (hora de Madrid) con la cota del intento (`unknown_usage_bound`) y reserva o rechaza en una sola transacción. Una reserva sin liquidar a los 5 min se carga como fila `unknown` por su cota (`sweep_expired_reservations`, también en el mantenimiento); un coste que llega tarde añade solo la diferencia.
- Sin consumo: 400, 401, 403, 404, 429 y el error en el cuerpo de OpenRouter. A la cota: otros 4xx, 5xx, timeouts y respuestas 200 sin uso.

### Política de avisos (`config.json → notifications`, `decide_alert_push`)

- Solo suenan (mención + ntfy) las alertas con margen suficiente, sin vendedor de 0 valoraciones ni «alto riesgo», hasta `push_max_per_hour`. El resto se publica en silencio (flag de Discord 4096) con una línea 🔕 y el motivo; con `silent_mode: "digest"` se agrupan en el resumen de las 21:00.
- **Compra asistida** (`is_top_deal`): la nota 10 de arbitraje CeX suena aunque se haya llegado al tope por hora, con su propio mínimo (`push_top_deal_min_profit_eur`) y prioridad 5 en ntfy. No hay compra automática.
- Radares `mode: "personal"` (componentes, HDD): avisan al llegar al tope, sin margen mínimo y nunca como compra asistida.

## Base de datos (`data/sniper.db`, SQLite WAL)

| Tabla | Contenido | Retención |
|---|---|---|
| `market_seen_items` | Observación global: último precio y estado (`seen`/`reserved`/`sold`); 4A.1 añade `first_seen_at` (NULL = anterior, cuenta como decidido para todos los radares), `content_sig`, `released_at`, `item_verdict` y `verdict_price` | 45 d |
| `radar_evaluations` | 4A.1. Una fila por anuncio y radar: `status` (`pending`, `evaluating`, `deferred`, `rejected`, `evaluated`, `expired`), etapa y motivo, precio y tope evaluados, huella, `criteria_version`, `pipeline_version`, `outcome_json` (identificación aparte de la decisión), intentos, motivo y siguiente intento del aplazado, reclamación (`claimed_by`, `claim_until`, `row_version`) | 45 d sin cambios |
| `notification_claims` | 4A.1. Aviso reclamado por anuncio (radar, dueño, fecha) | 7 d |
| `ai_budget_reservations` | 4A.1. Reserva por intento de IA: cota, `pending`/`settled`/`expired`/`settled_late`, caducidad, coste liquidado, proveedor, modelo, radar, anuncio | 60 d |
| `seen_items`, `vinted_seen_items` | Heredadas, duplicadas en `market_seen_items` (sin escrituras desde el 03/11) | 45 d |
| `cex_catalog_mirror`, `cex_query_hits`, `cex_cache` | Espejo del catálogo CeX y cachés de consulta | —, 2 d, 3 d |
| `ai_prescreen_cache`, `ai_eval_cache`, `ai_prompt_cache` | Cachés de IA | 7 d |
| `ai_cost_log` | Un intento por fila: tokens (entrada con imagen y caché incluidas; salida con razonamiento), `usd` cargado al presupuesto, `usd_estimated`, `usd_provider`, `cost_status` (NULL = legacy), `tariff_id`, `item_key`, `request_id`, `reservation_id` (único), intento, resultado y latencia (`rolled_up` = ya sumada a `ai_cost_daily`) | 60 d, solo si `rolled_up` |
| `ai_cost_daily` | Coste agregado por día UTC, plataforma, radar, modelo y tipo de llamada; columnas `*_v2` con la parte F0.3 (NULL en lo agregado antes) | — |
| `ai_tariffs` | Tarifas usadas (precios, vigencia, fuente, fecha de verificación), inmutables | — |
| `vision_verdicts` | Veredicto de visión resumido (fase `vision` o `alert`), título anonimizado y características versionadas | — |
| `prescreen_decisions` | Decisiones reales de la Puerta 1 (no el *fail-open*), título anonimizado y características | — |
| `item_embeddings`, `seen_image_hashes` | Deduplicación semántica y huellas de imagen | 30 d |
| `fraud_log`, `fraud_samples` | Señales antifraude y muestra del 10 % | 60 d, — |
| `seller_profile_cache`, `seller_reputation` | Perfil y reputación del vendedor | 7 d, — |
| `price_history` | Precios validados por IA | 90 d |
| `deals` | Alertas y cartera (`ALERTED`, `BOUGHT`, `SOLD`, `DISCARDED`); `alert_context_json` guarda el perfil del vendedor y la decisión de aviso | — |
| `alert_feedback` | Calificaciones manuales (`/calificar`), una fila por revisión. F0.4: ejes `identification_ok`, `opportunity_real`, `on_time` (`yes`/`no`/`unknown`; NULL = no preguntado), `quick_action`, `label_source` (NULL = anterior a F0.4), `item_key` y `features_json` anonimizado | — |
| `alert_outcomes`, `alert_outcome_checks` | Seguimiento: disponible/reservado/vendido/eliminado, visitas, retraso publicación→alerta | — |

Las tablas de cachés y registros se purgan en `run_db_maintenance` (cada 6 h, desde los escáneres), que antes conserva en las tablas sin purga lo útil para evaluar y entrenar, todo en una transacción (si falla, no cambia nada). `/purgar_vistas` también conserva antes de borrar. No se guardan fotos, vendedores ni la respuesta completa de la IA; los títulos van sin correos, URL, teléfonos ni @usuarios. Las alertas antiguas de eBay, Milanuncios, Cash Converters y TodoColección siguen en `deals`; esas tiendas se retiraron en diciembre de 2026.

## Herramientas (`tools/`)

| Herramienta | Uso |
|---|---|
| `deploy.sh` | Despliegue de una etiqueta (tests, copia, checkout, recreación, *healthy*). |
| `run_isolated.sh` | Python en un contenedor sin red con copia de la BD y sin secretos. |
| `backup_db.py`, `pull_backups.ps1` | Copias diarias/semanales y descarga al portátil. |
| `config_diff.py` | Diferencias y sincronización entre `config.json` y `data/config.json`. |
| `cost_report.py` | Coste de IA (solo lectura): presupuesto con las mismas cifras que el cortafuegos, ventana reciente, histórico, recálculo con tarifas verificadas y conciliación (`--add-statement`, `--usd-per-eur`). |
| `top_deals_report.py`, `cadence_report.py`, `latency_report.py`, `metrics_report.py` | Informes de solo lectura (precisión por nota, cadencias, latencias, embudo). |
| `replay_filters.py` | Repite la Puerta 0 sobre alertas reales (aislado). |
| `ab_image_resolution.py` | A/B de resolución de imagen (simulado por defecto; `--live` requiere aprobación). |
